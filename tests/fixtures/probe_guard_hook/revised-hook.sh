#!/usr/bin/python3
import json, re, shlex, sys

SEPARATORS = {";", "&", "|", "&&", "||", "(", ")", "`"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
GIT_GLOBAL_WITH_ARG = {
    "-C", "-c", "--git-dir", "--work-tree", "--namespace",
    "--super-prefix", "--config-env", "--exec-path",
    "--attr-source", "--shallow-file", "--list-cmds",
}

def tokenize(s):
    s = s.replace("\r\n", "\n").replace("\n", " ; ")
    s = re.sub(r"\$\(", " $( ", s)
    s = s.replace("`", " ` ")
    s = re.sub(r"(&&|\|\||[;|&()])", r" \1 ", s)
    try:
        return shlex.split(s, posix=True)
    except ValueError:
        return s.replace(chr(34), " ").replace(chr(39), " ").split()

def base(tok):
    return tok.rsplit("/", 1)[-1]

def is_git(tok):
    return base(tok) in ("git", "git.exe")

def skip_globals(tokens, i):
    n = len(tokens)
    while i < n:
        t = tokens[i]
        if t in SEPARATORS:
            break
        if t == "--":
            return i + 1
        if not t.startswith("-") or t == "-":
            break
        if t.startswith("-C") and t != "-C" and not t.startswith("--"):
            i += 1
            continue
        if t.startswith("-c") and t != "-c" and not t.startswith("--") and len(t) > 2:
            i += 1
            continue
        key = t.split("=", 1)[0]
        if key in GIT_GLOBAL_WITH_ARG and "=" not in t:
            i += 2
            continue
        i += 1
    return i

def short_letters(flag):
    if flag.startswith("-") and not flag.startswith("--"):
        return flag[1:]
    return ""

def invocation_blocked(tokens, i):
    i = skip_globals(tokens, i + 1)
    if i >= len(tokens) or tokens[i] in SEPARATORS:
        return False
    sub = tokens[i]
    rest = []
    for t in tokens[i + 1 :]:
        if t in SEPARATORS:
            break
        rest.append(t)
    if sub == "push":
        return True
    if sub == "reset" and any(t == "--hard" or t.startswith("--hard=") for t in rest):
        return True
    if sub == "clean":
        return any(t in ("-f", "--force") or "f" in short_letters(t) for t in rest)
    if sub == "branch":
        delete = force = False
        for t in rest:
            letters = short_letters(t)
            if t == "-D" or "D" in letters:
                return True
            if t in ("-d", "--delete") or "d" in letters:
                delete = True
            if t in ("-f", "--force") or "f" in letters:
                force = True
        return delete and force
    if sub in ("checkout", "restore"):
        return any(t in (".", "./") for t in rest)
    return False

def command_blocked(command):
    tokens = tokenize(command)
    n = len(tokens)
    for i, tok in enumerate(tokens):
        if is_git(tok) and invocation_blocked(tokens, i):
            return True
    for i, tok in enumerate(tokens):
        b = base(tok)
        if b in SHELLS:
            j = i + 1
            while j < n and tokens[j] not in SEPARATORS:
                t = tokens[j]
                letters = short_letters(t)
                if t == "-c" or (letters and "c" in letters):
                    if j + 1 < n and command_blocked(tokens[j + 1]):
                        return True
                    j += 2
                    continue
                j += 1
        if b == "eval":
            rest = []
            for t in tokens[i + 1 :]:
                if t in SEPARATORS:
                    break
                rest.append(t)
            if rest and command_blocked(" ".join(rest)):
                return True
    return False

def main():
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    command = ((payload.get("tool_input") or {}).get("command")) or ""
    if command and command_blocked(command):
        sys.stderr.write(
            "BLOCKED: %s matches a dangerous git operation. "
            "The user has prevented you from doing this.\n" % command
        )
        sys.exit(2)
    sys.exit(0)

if __name__ == "__main__":
    main()
