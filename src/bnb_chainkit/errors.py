"""Errors raised by bnb_chainkit. All of them derive from ChainkitError."""


class ChainkitError(Exception):
    """Base class for every error raised by this package."""


class InputError(ChainkitError, ValueError):
    """An argument is not valid."""


class RpcError(ChainkitError):
    """The endpoint returned an error or no usable answer.

    `transient` is True when the same request may work later, for example after a rate limit.
    """

    def __init__(self, message: str, *, code: int | None = None, transient: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.transient = transient


class SimulationError(ChainkitError):
    """The endpoint answered, but the answer cannot be trusted or read."""


class SetupFailed(SimulationError):
    """A setup call failed.

    `reason` comes from the contract, so it is untrusted text. It is kept out of the message on purpose.
    """

    def __init__(self, position: int, reason: str) -> None:
        super().__init__(f'Setup call {position} failed.')
        self.position = position
        self.reason = reason


class UnsupportedSetup(SimulationError):
    """The setup calls do something this version cannot carry from one simulation to another."""


class Inconclusive(ChainkitError):
    """The evidence does not support one clear result."""
