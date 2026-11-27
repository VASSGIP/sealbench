"""Exception hierarchy. Every protocol violation is a ``SealError``."""


class SealError(RuntimeError):
    """Base class: the commitment protocol was violated; the step aborted."""


class DirtyTreeError(SealError):
    """The git working tree has uncommitted or untracked changes."""


class HashMismatchError(SealError):
    """A file on disk does not match the hash committed earlier."""


class LabelsReadableError(SealError):
    """Ground-truth label files are readable while they must be locked."""


class CompletenessError(SealError):
    """Scored IDs, sealed label IDs and manifest IDs do not match exactly."""


class ProtocolOrderError(SealError):
    """A step was attempted before the steps it depends on were completed."""
