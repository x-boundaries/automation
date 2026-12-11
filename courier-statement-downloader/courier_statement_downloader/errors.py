"""Fail-closed result codes.

Every result the downloader can report has one code, one exit status and a
fixed operator message. Messages never carry portal text, URLs with queries,
credentials or file contents, so they are safe for logs and alert emails.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_CONFIG = 2            # fix the local config or the stored login
EXIT_NOT_YET = 10          # nothing to do yet; the next daily run tries again
EXIT_ACTION_REQUIRED = 20  # a person must look at the login or the portal
EXIT_FAILED = 30           # stopped fail-closed; investigate before rerunning
EXIT_BUSY = 40             # another run holds the lock

# code -> (exit status, operator message)
CODES: dict[str, tuple[int, str]] = {
    "LL_OK": (EXIT_OK, "Done."),
    "LL_ALREADY_FILED": (EXIT_OK, "This month is already filed. Nothing to do."),
    "LL_CONFIG_INVALID": (EXIT_CONFIG, "The local config file is missing or invalid."),
    "LL_CREDENTIALS_MISSING": (EXIT_CONFIG, "The portal login is not set for this run."),
    "LL_BROWSER_UNAVAILABLE": (EXIT_CONFIG, "The bot's browser could not start on this PC."),
    "LL_LOGIN_FAILED": (EXIT_ACTION_REQUIRED, "The portal refused the login. Check the stored login; the bot does not retry today."),
    "LL_LOGIN_UNCLEAR": (EXIT_ACTION_REQUIRED, "The portal did not clearly accept or refuse the login. The login block says why; the bot does not retry today."),
    "LL_OTP_REQUIRED": (EXIT_ACTION_REQUIRED, "The portal asked for a one-time code. The bot never enters codes; a person must log in."),
    "LL_CAPTCHA": (EXIT_ACTION_REQUIRED, "The portal showed a bot check. The bot stopped and does not retry today."),
    "LL_LAYOUT_DRIFT": (EXIT_FAILED, "The portal page did not look as expected. The bot stopped without filing anything."),
    "LL_NOT_YET_AVAILABLE": (EXIT_NOT_YET, "The statement for this month is not listed yet."),
    "LL_FILE_INVALID": (EXIT_FAILED, "A downloaded file was not a valid statement file. Nothing was filed."),
    "LL_GUARD_BLOCKED": (EXIT_FAILED, "The read-only guard refused a request or page outside the statement pages. The run stopped."),
    "LL_DUPLICATE_CONFLICT": (EXIT_FAILED, "This month was already filed with different contents. The new copy is kept for review."),
    "LL_RUN_IN_PROGRESS": (EXIT_BUSY, "Another run is in progress."),
    "LL_STATE_ERROR": (EXIT_FAILED, "The local state or staging folder could not be used."),
    "LL_RUN_INTERRUPTED": (EXIT_FAILED, "An earlier run today ended without a result after the login was sent. The bot does not log in again today."),
    "LL_UNEXPECTED_ERROR": (EXIT_FAILED, "The run stopped on an unexpected error. Nothing more is tried today if the login was sent."),
}


class CourierError(Exception):
    """A coded, operator-safe failure."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in CODES or CODES[code][0] == EXIT_OK:
            raise ValueError("unknown failure code")
        self.code = code
        self.exit_status, self.message = CODES[code]
        # A short fixed hint chosen by this code, never portal text.
        self.detail = detail
        # Set by the portal on LL_LAYOUT_DRIFT only: the step that drifted (a
        # fixed hint or a selector's config key) and, per selector key, how many
        # elements matched and how many were visible. Counts only, never text.
        self.drift: dict[str, object] | None = None
        super().__init__(code)
