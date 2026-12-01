"""The error types the whole core shares. Kept alone so any module can raise them without import cycles."""


class UserError(Exception):
    """A problem to show the user as is (a 422, not a crash)."""
