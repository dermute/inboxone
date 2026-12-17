class ServiceError(Exception):
    """A mailbox operation failure with a public, credential-free message."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
