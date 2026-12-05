"""Validator package initialiser."""

__all__ = [
    'STIXTemplateValidator',
    'ProfileValidationError',
    'ObjectStore',
    'NullObjectStore',
    'LocalFolderObjectStore',
    'ChainedObjectStore',
]

try:
    from .STIXTemplateValidator import STIXTemplateValidator
    from .ProfileValidationError import ProfileValidationError
    from .ObjectStore import ObjectStore, NullObjectStore, LocalFolderObjectStore, ChainedObjectStore
except ImportError:
    from STIXTemplateValidator import STIXTemplateValidator
    from ProfileValidationError import ProfileValidationError
    from ObjectStore import ObjectStore, NullObjectStore, LocalFolderObjectStore, ChainedObjectStore
