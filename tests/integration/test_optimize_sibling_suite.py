import pytest


@pytest.mark.integration
def test_sibling_suite_stages_candidate_skill() -> None:
    pytest.skip("integration sibling suite requires full eval harness")
