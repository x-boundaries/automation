"""Fail-closed result codes.

Every result the downloader can report has one code, one exit status and a
fixed operator message. Messages never carry portal text, URLs with queries,
tokens or file contents, so they are safe for logs and alert emails.
"""

from __future__ import annotations

EXIT_OK = 0
EXIT_CONFIG = 2            # fix the local config or the PC's set-up
EXIT_NOT_YET = 10          # nothing to do yet; the next daily run tries again
EXIT_ACTION_REQUIRED = 20  # a person must sign in again (one email says so)
EXIT_FAILED = 30           # stopped fail-closed; a builder looks before the next run
EXIT_BUSY = 40             # another run holds the lock

# code -> (exit status, operator message)
CODES: dict[str, tuple[int, str]] = {
    "LL_OK": (EXIT_OK, "Done."),
    "LL_ALREADY_FILED": (EXIT_OK, "This month is already filed. Nothing to do."),
    "LL_NOTHING_DUE": (EXIT_OK, "Nothing is due today. The portal was not opened."),
    "LL_CONFIG_INVALID": (EXIT_CONFIG, "The local config file is missing or invalid."),
    "LL_BROWSER_UNAVAILABLE": (EXIT_CONFIG, "The bot's browser could not start on this PC."),
    "LL_SIGN_IN_NEEDED": (EXIT_ACTION_REQUIRED, "The portal needs a person to sign in again. The bot stopped and does not open the portal again until a new sign-in."),
    "LL_WRONG_ACCOUNT": (EXIT_ACTION_REQUIRED, "The saved sign-in is for a different account. The bot stopped and does not open the portal again until a new sign-in."),
    "LL_LAYOUT_DRIFT": (EXIT_FAILED, "The portal page did not look as expected. The bot stopped without filing anything."),
    "LL_NOT_YET_AVAILABLE": (EXIT_NOT_YET, "The statement for this month is not listed yet."),
    "LL_FILE_INVALID": (EXIT_FAILED, "A statement file did not arrive, or was not a valid statement file. Nothing was filed."),
    "LL_GUARD_BLOCKED": (EXIT_FAILED, "The read-only guard refused a request or page outside the statement pages. The run stopped."),
    "LL_DUPLICATE_CONFLICT": (EXIT_FAILED, "This month was already filed with different contents. The new copy is kept for review."),
    "LL_COPY_FAILED": (EXIT_FAILED, "A filed statement could not be copied to the shared drive folder. It is safe on this PC and the next run tries again."),
    "LL_RUN_IN_PROGRESS": (EXIT_BUSY, "Another run, or the sign-in window, is in progress."),
    "LL_STATE_ERROR": (EXIT_FAILED, "The local state, staging or session folder could not be used."),
    "LL_UNEXPECTED_ERROR": (EXIT_FAILED, "The run stopped on an unexpected error."),
}

# Why a session ended (LL_SIGN_IN_NEEDED). A closed list: each has one fixed
# plain-English line in the alert email.
SIGN_IN_REASONS = (
    "no_session",           # no saved sign-in, or the page shows the signed-out state
    "login_page",           # the portal sent the browser to its sign-in page
    "human_check",          # a human check (captcha) showed or was requested (not the refused SDK script)
    "session_refused",      # the portal answered that the sign-in is no longer valid
    "refresh_refused",      # the page's own sign-in renewal was refused or failed
    "unexpected_response",  # a page or a needed answer failed, or the signed-in page never showed
)
# Codes that latch: one email, then no portal visit until a new sign-in.
LATCH_CODES = ("LL_SIGN_IN_NEEDED", "LL_WRONG_ACCOUNT")


class CourierError(Exception):
    """A coded, operator-safe failure."""

    def __init__(self, code: str, detail: str = "") -> None:
        if code not in CODES or CODES[code][0] == EXIT_OK:
            raise ValueError("unknown failure code")
        if code == "LL_SIGN_IN_NEEDED" and detail not in SIGN_IN_REASONS:
            raise ValueError("unknown sign-in reason")
        self.code = code
        self.exit_status, self.message = CODES[code]
        # A short fixed hint chosen by this code, never portal text. For
        # LL_SIGN_IN_NEEDED it is the reason (one of SIGN_IN_REASONS).
        self.detail = detail
        # Set by the portal on LL_LAYOUT_DRIFT, and on LL_FILE_INVALID when a
        # request got no answer: the step that drifted (a fixed hint or a
        # selector's config key) and, per selector key, how many elements
        # matched and how many were visible. Counts only, never text.
        self.drift: dict[str, object] | None = None
        super().__init__(code)
