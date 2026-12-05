# Upload Assistant © 2025 Audionut & wastaken7 — Licensed under UAPL v1.0
from typing import Any


class LoginError(Exception):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        default_message = "An error occurred while logging in"
        # if any arguments are passed...
        # If you inherit from the exception that takes message as a keyword
        # maybe you will need to check kwargs here
        if args:
            # ... pass them to the super constructor
            super().__init__(*args, **kwargs)
        else:  # else, the exception was raised without arguments ...
            # ... pass the default message to the super constructor
            super().__init__(default_message, **kwargs)


class UploadError(Exception):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        default_message = "An error occurred while uploading"
        # if any arguments are passed...
        # If you inherit from the exception that takes message as a keyword
        # maybe you will need to check kwargs here
        if args:
            # ... pass them to the super constructor
            super().__init__(*args, **kwargs)
        else:  # else, the exception was raised without arguments ...
            # ... pass the default message to the super constructor
            super().__init__(default_message, **kwargs)


class XEMNotFoundError(Exception):
    pass


class WeirdSystemError(Exception):
    pass


class ManualDateError(Exception):
    pass


class NoAudioMediaError(Exception):
    pass


class UnreadableMediaError(Exception):
    """MediaInfo returned no streams, so the file is incomplete or cannot be read."""


class UnsupportedSiteCheckError(Exception):
    """The release cannot be checked in site_check mode, so it is skipped."""


class TrackerRuleError(Exception):
    """A tracker rule the release certainly breaks, judged from data that is known.

    Raise it from ``get_additional_checks`` instead of returning False when uploading
    anyway could not succeed (for example a year or category the tracker never accepts).
    The tracker is then skipped without asking. Return False for anything that needs a
    person's judgement or rests on metadata that may be wrong, so the user is still asked.
    """

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason
