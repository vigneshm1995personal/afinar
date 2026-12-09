"""Mac helper (OSS): connect a Mac to a hosted Afinar AI and run deploy jobs.

Optional add-on — no Afinar AI account required for the rest of the CLI. The
helper only makes OUTBOUND HTTPS calls (polls an authenticated endpoint); it
never listens on a port.
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import IO

from afinar.deploy import get_adapter
from afinar.errors import (
    SKILL_CHANGED_MESSAGE,
    AfinarError,
    SkillGateError,  # noqa: F401 — tests use helper_mod.SkillGateError (test_helper.py)
    customer_job_error,
)
from afinar.http_retry import (
    RetryableStatus,
    call_with_retry,
    is_retryable_status,
    retry_after_from_response,
)
from afinar.ingest import ingest_skill
from afinar.launchd import (
    Runner,
    afinar_binary,
    launch_agents_dir,
    migrate_legacy_agent,
    write_launch_agent,
)
from afinar.pack import skill_pack_hash

CONFIG_DIR = Path.home() / ".config" / "skillgate"
CONFIG_PATH = CONFIG_DIR / "helper.json"
LAUNCH_AGENT_LABEL = "com.afinar.helper"
_MAX_BUNDLE_BYTES = 100 * 1024 * 1024
_MAX_BUNDLE_FILES = 2000
_UNREACHABLE = "Couldn't reach Afinar AI. Try again."
_INSTALL_FAILED = "Couldn't install this skill."


def helper_config_path() -> Path:
    return CONFIG_PATH


def _http_post(
    url: str,
    payload: dict,
    *,
    headers: dict | None = None,
    retries: bool = False,
) -> dict:
    data = json.dumps(payload).encode("utf-8")
    hdrs = {"Content-Type": "application/json", **(headers or {})}
    req = urllib.request.Request(url, data=data, method="POST", headers=hdrs)  # noqa: S310 - URL is the user's paired Afinar AI base (https or loopback, enforced at connect)
    return _read_json(req, timeout=60, retries=retries)


def _request_error(exc: BaseException) -> AfinarError:
    if isinstance(exc, urllib.error.HTTPError):
        return AfinarError(_http_error(exc))
    return AfinarError(_UNREACHABLE)


class _StripAuthRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is None:
            return None
        old = urllib.parse.urlparse(req.full_url)
        new = urllib.parse.urlparse(newurl)
        if (old.scheme, old.hostname, old.port) == (new.scheme, new.hostname, new.port):
            return new_req
        stripped = {
            key: value for key, value in new_req.header_items() if key.lower() != "authorization"
        }
        return urllib.request.Request(  # noqa: S310 - redirect target already accepted by the stdlib redirect handler
            newurl,
            data=new_req.data,
            headers=stripped,
            method=new_req.get_method(),
        )


_HELPER_OPENER: urllib.request.OpenerDirector | None = None


def _helper_opener() -> urllib.request.OpenerDirector:
    global _HELPER_OPENER
    if _HELPER_OPENER is None:
        _HELPER_OPENER = urllib.request.build_opener(_StripAuthRedirectHandler())
    return _HELPER_OPENER


def _urlopen(req: urllib.request.Request, *, timeout: int):
    return _helper_opener().open(req, timeout=timeout)


def _urlopen_bytes(req: urllib.request.Request, *, timeout: int, retries: bool = True) -> bytes:
    def _once() -> bytes:
        try:
            with _urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if is_retryable_status(exc.code):
                raise RetryableStatus(
                    exc.code,
                    retry_after=retry_after_from_response(exc),
                    response=exc,
                ) from exc
            raise _request_error(exc) from exc

    try:
        return call_with_retry(_once, retries=retries)
    except RetryableStatus as exc:
        source = exc.response
        if isinstance(source, BaseException):
            raise _request_error(source) from exc
        raise AfinarError(_UNREACHABLE) from exc
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        http.client.HTTPException,
    ) as exc:
        raise _request_error(exc) from exc


def _http_get(url: str, *, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, method="GET", headers=headers or {})  # noqa: S310 - URL is the user's paired Afinar AI base (https or loopback, enforced at connect)
    return _urlopen_bytes(req, timeout=120)


def _read_json(req: urllib.request.Request, *, timeout: int, retries: bool = True) -> dict:
    body = _urlopen_bytes(req, timeout=timeout, retries=retries)
    if not body:
        return {}
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise AfinarError(_UNREACHABLE) from exc
    return parsed if isinstance(parsed, dict) else {}


def _http_error(exc: urllib.error.HTTPError) -> str:
    try:
        data = json.loads(exc.read().decode("utf-8"))
        detail = data.get("detail") if isinstance(data, dict) else None
        if isinstance(detail, dict) and detail.get("message"):
            return customer_job_error(str(detail["message"]))
        if isinstance(detail, str):
            return customer_job_error(detail)
    except (OSError, ValueError):
        pass
    return f"Request failed ({exc.code})."


def _require_secure_url(base: str) -> None:
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme == "https":
        return
    if parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return
    raise AfinarError("Use an https:// URL for the hosted Afinar AI (the device token is secret).")


def _write_helper_config(path: Path, config: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    text = json.dumps(config, indent=2) + "\n"
    fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".helper-", suffix=".json")
    closed = False
    try:
        os.write(fd, text.encode("utf-8"))
        os.fchmod(fd, 0o600)
        os.close(fd)
        closed = True
        os.replace(tmp_path, path)
    finally:
        if not closed:
            os.close(fd)
        leftover = Path(tmp_path)
        if leftover.is_file() and leftover != path:
            leftover.unlink(missing_ok=True)


def connect(url: str, code: str, name: str | None = None) -> dict:
    """Exchange a one-time pairing code for a device token (stored 0600)."""
    base = (url or "").rstrip("/")
    if not base:
        raise AfinarError("A hosted Afinar AI URL is required.")
    _require_secure_url(base)
    payload = {"code": code}
    if name:
        payload["name"] = name
    data = _http_post(f"{base}/api/helper/pairing-codes/exchange", payload)
    token = data.get("token")
    device_id = data.get("device_id")
    if not token or not device_id:
        raise AfinarError("The pairing code was rejected or already used.")
    config = {
        "url": base,
        "token": token,
        "device_id": device_id,
        "name": data.get("name") or name or "Mac",
    }
    _write_helper_config(helper_config_path(), config)
    return config


def load_helper_config(path: Path | None = None) -> dict | None:
    target = path or helper_config_path()
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not data.get("url") or not data.get("token"):
        return None
    return data


def _auth_headers(config: dict) -> dict:
    return {
        "Authorization": f"Bearer {config['token']}",
        "Content-Type": "application/json",
    }


def _friendly_reason(exc: BaseException) -> str:
    if isinstance(exc, AfinarError):
        return customer_job_error(exc.message)
    if isinstance(exc, (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException)):
        return _UNREACHABLE
    message = str(exc).strip() or exc.__class__.__name__
    return customer_job_error(message[:200]) or _INSTALL_FAILED


def _failed_result(targets: list, error: str) -> dict:
    return {
        "status": "failed",
        "error": error,
        "targets": [{"target": t, "status": "failed", "error": error} for t in targets],
    }


def _mismatch_result(targets: list) -> dict:
    return _failed_result(targets, SKILL_CHANGED_MESSAGE)


def _extract_bundle(bundle: bytes, work: Path) -> Path:
    """Extract a bundle defensively: no path traversal, no zip bombs.

    ``zipfile`` sanitizes ``..`` and absolute members on modern Python, but a
    bundle comes from a remote host, so validate each member's resolved target
    stays under ``work`` and cap size / file counts explicitly.
    """
    if len(bundle) > _MAX_BUNDLE_BYTES:
        raise AfinarError("The skill bundle is too large to install.")
    try:
        with zipfile.ZipFile(io.BytesIO(bundle)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_BUNDLE_FILES:
                raise AfinarError("The skill bundle has too many files.")
            total = 0
            for info in infos:
                total += info.file_size
                try:
                    (work / info.filename).resolve().relative_to(work.resolve())
                except ValueError as exc:
                    raise AfinarError("The skill bundle contains an unsafe path.") from exc
            if total > _MAX_BUNDLE_BYTES:
                raise AfinarError("The skill bundle expands to too much data.")
            zf.extractall(work)
    except zipfile.BadZipFile as exc:
        raise AfinarError("The skill bundle is not a valid zip file.") from exc
    return work


def process_job(url: str, config: dict, job: dict) -> dict:
    """Download + verify + install a job. Returns a results payload."""
    job_id = job["id"]
    skill_name = job["skill_name"]
    expected_hash = job.get("skill_md_hash") or ""
    targets = [t for t in (job.get("targets") or []) if t]
    headers = {"Authorization": f"Bearer {config['token']}"}
    mismatch = _mismatch_result(targets)
    bundle = _http_get(f"{url}/api/helper/bundles/{job_id}", headers=headers)
    from afinar.allow_root import set_cli_allow_root

    with tempfile.TemporaryDirectory(prefix="sg-helper-") as td:
        root = Path(td)
        _extract_bundle(bundle, root)
        set_cli_allow_root(root)
        try:
            manifest_path = root / "manifest.json"
            if not manifest_path.is_file():
                return _failed_result(targets, _INSTALL_FAILED)
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return _failed_result(targets, _INSTALL_FAILED)
            if manifest.get("skill_md_hash") != expected_hash:
                return mismatch
            skill_dir = root / skill_name
            if not skill_dir.is_dir() or skill_pack_hash(skill_dir) != expected_hash:
                return mismatch
            try:
                loaded = ingest_skill(skill_dir)
            except AfinarError as exc:
                return _failed_result(targets, _friendly_reason(exc))
            results: list[dict] = []
            failed = False
            for target in targets:
                try:
                    get_adapter(target).install(skill=loaded, source=skill_dir, remote_gated=True)
                    results.append({"target": target, "status": "installed"})
                except AfinarError as exc:
                    failed = True
                    results.append(
                        {"target": target, "status": "failed", "error": _friendly_reason(exc)}
                    )
                except Exception as exc:  # noqa: BLE001 — surfaced as a friendly reason
                    failed = True
                    results.append(
                        {"target": target, "status": "failed", "error": _friendly_reason(exc)}
                    )
            return {"status": "installed" if not failed else "failed", "targets": results}
        finally:
            set_cli_allow_root(None)


def run_helper(config: dict, *, once: bool = False, sleep_sec: int = 5) -> None:
    """Poll for jobs (outbound only), run them, report results."""
    url = config["url"].rstrip("/")
    headers = _auth_headers(config)
    while True:
        try:
            polled = _http_post(f"{url}/api/helper/poll", {}, headers=headers)
        except AfinarError:
            polled = {}
        job = polled.get("job") if isinstance(polled, dict) else None
        if job:
            try:
                result = process_job(url, config, job)
            except Exception as exc:  # noqa: BLE001 — claimed jobs must report failed
                result = _failed_result(job.get("targets") or [], _friendly_reason(exc))
            try:  # noqa: SIM105
                _http_post(
                    f"{url}/api/helper/results/{job['id']}",
                    result,
                    headers=headers,
                    retries=True,
                )
            except AfinarError:
                pass
        if once:
            return
        time.sleep(max(1, sleep_sec))


def install_launchd_plist(*, runner: Runner | None = None) -> Path:
    """Write a macOS LaunchAgent that runs ``afinar helper`` hands-off."""
    if sys.platform != "darwin":
        raise AfinarError("LaunchAgent autostart is macOS-only.")
    launch_dir = launch_agents_dir()
    migrate_legacy_agent(launch_dir, LAUNCH_AGENT_LABEL, runner=runner)
    return write_launch_agent(
        launch_dir,
        label=LAUNCH_AGENT_LABEL,
        program_arguments=[afinar_binary(), "helper"],
        keep_alive=False,
    )
