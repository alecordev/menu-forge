"""Exception hierarchy. Everything user-facing derives from MenuForgeError."""


class MenuForgeError(Exception):
    """Base class: the message is safe to show to the user as-is."""


class ConfigError(MenuForgeError):
    """The configuration file is missing, malformed or inconsistent."""


class OptionError(MenuForgeError):
    """A command option is unknown, missing or has an invalid value."""


class CommandError(MenuForgeError):
    """A command cannot run as requested (bad selection, missing dependency...)."""


class UnsupportedError(CommandError):
    """The operation is not available on this platform."""


class Cancelled(MenuForgeError):
    """The user cancelled the operation."""

    def __init__(self, message: str = "Cancelled") -> None:
        super().__init__(message)
