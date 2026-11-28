class ThreadsWebError(Exception):
    pass


class ThreadsWebSessionRejected(ThreadsWebError):
    pass


class ThreadsWebAccountBlocked(ThreadsWebError):
    pass


class ThreadsWebActionFailed(ThreadsWebError):
    pass
