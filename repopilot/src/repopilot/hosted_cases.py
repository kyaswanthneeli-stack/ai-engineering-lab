"""Repository-owned cases eligible for execution on the hosted worker."""

RUNNER_REPO = "kyaswanthneeli-stack/ai-engineering-lab"

CASE_SUBDIRS = {
    1: "repopilot/fixtures/calculator-buggy",
    3: "repopilot/fixtures/invoice-multifile",
}
# Issue #3 was already fixed on main. A live replay needs the buggy fixture.
CASE_BASES = {3: "a5fe9d8ce292d1283ee12dea9e8f950861004e7c"}
