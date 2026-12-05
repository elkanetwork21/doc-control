class ApiError(Exception):
    """Error yang aman ditampilkan ke klien (pesan dalam bahasa Indonesia)."""

    def __init__(self, status, code, message, extra=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}

    def to_dict(self):
        payload = {"error": self.code, "message": self.message}
        payload.update(self.extra)
        return payload


class StorageError(Exception):
    pass
