"""Exception types raised by Layfigure Import."""
from __future__ import annotations


class LayfigureImportError(Exception):
    """Base class for all errors raised by this package."""


class UnsupportedFormatError(LayfigureImportError):
    """The source is not something we can unpack (.exe installer, unknown)."""


class NoExtractorError(LayfigureImportError):
    """No external tool able to unpack this archive type is installed."""


class ExtractionError(LayfigureImportError):
    """The archive is corrupt, encrypted, too large, or the tool failed."""


class NoContentError(LayfigureImportError):
    """The bundle unpacked fine but contains no DAZ/Poser content."""


class ManifestError(LayfigureImportError):
    """layfigure_library.json exists but cannot be read or is the wrong format."""
