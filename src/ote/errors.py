class OTEError(Exception):
    """Base exception for OTE failures."""


class GitRepositoryError(OTEError):
    """The repository or Git operation is invalid."""


class InvalidCommitError(GitRepositoryError):
    """A required Git commit reference could not be resolved."""


class MissingBaselineError(InvalidCommitError):
    """The baseline commit is missing or invalid."""
