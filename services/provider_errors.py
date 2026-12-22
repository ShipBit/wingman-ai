"""Which provider errors the user gets to see.

The rule: an error of the provider the user picked is shown, one of any other provider is not. Providers retire models,
change routes and have outages all the time, and every config names a model for each of them, used or not. Whatever is
not shown is in the log.
"""

from api.enums import LogType
from services.printr import Printr

printr = Printr()

FAILURES_BEFORE_NEWS = 3
"""One timeout is no news: the call falls back and the next one works. This many in a row are an outage."""


def _refuses_the_key(error: Exception) -> bool:
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None) or getattr(error, "status_code", None) or getattr(error, "code", None)
    if status in (401, 403):
        return True
    # Google and xAI answer 400 for a wrong key and only say so in the text.
    return status == 400 and "api key" in f"{error} {getattr(response, 'text', '')}".lower()


def report_failed_lookup(
    provider: str, error: Exception, what: str = "models", in_use: bool = False, own_key: bool = True
) -> None:
    """A list for a picker could not be loaded. A refused key is always shown: the client only asks for the lists of
    the provider picked in front of it, and that choice may not be saved yet. ``own_key`` is off for the subscription,
    which has none."""
    printr.print(f"{provider}: could not load the {what}: {error}", color=LogType.WARNING, server_only=True)
    if own_key and _refuses_the_key(error):
        printr.toast_error(f"{provider} does not accept your API key for this. Please check the key in the settings.")
    elif in_use:
        printr.toast_error(f"{provider} did not send its list of {what}. Please try again later.")


class Outage:
    """Tells the user once that a model working in the background fails, and again only after it has worked.

    The support and the decision model are called several times a turn, and a turn goes on without them. One toast per
    failed call would bury the user; none leaves them wondering why memory or commands got worse.
    """

    def __init__(self):
        self._failures = 0
        self._told = False

    def worked(self) -> None:
        self._failures = 0
        self._told = False

    def failed(self, message: str, needs_the_user: bool = False) -> None:
        """``needs_the_user``: it will not pass by itself (a wrong key, a model that is gone), so say it at once."""
        self._failures += 1
        if self._told or not (needs_the_user or self._failures >= FAILURES_BEFORE_NEWS):
            return
        self._told = True
        printr.toast_error(message)
