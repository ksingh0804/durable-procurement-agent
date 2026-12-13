"""Domain exceptions for the procurement agent."""


class ProcurementError(Exception):
    """Base error for procurement agent failures."""


class SimulatedCrashError(ProcurementError):
    """Raised intentionally after checkpointing to demo durable recovery."""

    def __init__(self, step: str, run_id: str) -> None:
        self.step = step
        self.run_id = run_id
        super().__init__(
            f"Simulated crash after step '{step}' for run '{run_id}'. "
            f"Resume with: procurement-agent resume {run_id}"
        )


class CredentialScopeError(ProcurementError):
    """Raised when secrets are requested outside an authorized execution scope."""


class ApprovalRequiredError(ProcurementError):
    """Raised when execute is attempted before human approval."""


class WorkflowStateError(ProcurementError):
    """Raised for invalid workflow state transitions."""


class GraphLookupError(ProcurementError):
    """Raised when required graph entities cannot be found."""


class AdapterConfigurationError(ProcurementError):
    """Raised when a live adapter is selected without required env/config."""
