"""Shared artifact-kind and write-mode rules for the public tools and guidance."""


WRITE_MODE_BY_KIND = {
    "worklog": "append",
    "handoff": "append",
    "review_log": "append",
    "decision": "replace",
    "review_protocol": "replace",
    "test_strategy": "replace",
    "operation_matrix": "replace",
    "capability_dossier": "replace",
}
