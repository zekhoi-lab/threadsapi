from threads_api import reasons


class ThreadsWebError(Exception):
    default_reason = reasons.ACTION_FAILED

    def __init__(self, message: str = "", reason: str = ""):
        super().__init__(message)
        self.reason = reason or self.default_reason


class ThreadsWebSessionRejected(ThreadsWebError):
    default_reason = reasons.SESSION_EXPIRED


class ThreadsWebAccountBlocked(ThreadsWebError):
    default_reason = reasons.CHECKPOINT


class ThreadsWebActionFailed(ThreadsWebError):
    default_reason = reasons.ACTION_FAILED
