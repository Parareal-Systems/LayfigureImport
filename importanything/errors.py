"""Exception types raised by ImportAnything."""
from __future__ import annotations


class ImportAnythingError(Exception):
    """Base class for all errors raised by this package."""


class UnsupportedFormatError(ImportAnythingError):
    """The source is not something we can unpack (.exe installer, unknown)."""


class NoExtractorError(ImportAnythingError):
    """No external tool able to unpack this archive type is installed."""


class ExtractionError(ImportAnythingError):
    """The archive is corrupt, encrypted, too large, or the tool failed."""


class NoContentError(ImportAnythingError):
    """The bundle unpacked fine but contains no DAZ/Poser content."""


class ManifestError(ImportAnythingError):
    """layfigure_library.json exists but cannot be read or is the wrong format."""
