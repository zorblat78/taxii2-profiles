"""The profiles this service validates against, read once from a folder at startup.

Every ``*.json`` file in the folder is a profile. It is identified by its file name without
``.json`` and shown by its ``name`` when the template has one (otherwise by that file name), with
its ``description`` if it has one. Each profile is checked with the validator when it is loaded: a
profile that fails is still listed, with its problems, but cannot be chosen. A profile with a
``question_order`` can also be used by the guided builder; entries that name no rule, or that are
listed twice, are reported as warnings and skipped.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Union


@dataclass
class Profile:
    """One profile file and the result of checking it at startup."""
    name: str  # the file name without .json; the key the GUI and API use to pick the profile
    path: Path
    template: Optional[Dict[str, Any]] = None  # the parsed profile; None if it could not be loaded
    errors: List[str] = field(default_factory=list)  # why the profile is not valid; empty if it is
    warnings: List[str] = field(default_factory=list)  # problems with question_order; the profile still works
    label: str = ''  # the name shown in the GUI (the profile's "name", else the file name)
    description: Optional[str] = None

    @property
    def valid(self) -> bool:
        """The profile loaded and passed the validator's checks, so it can be chosen."""
        return self.template is not None and not self.errors

    @property
    def has_questions(self) -> bool:
        """The guided builder can be used: the profile lists questions in question_order."""
        return self.valid and bool(self.template.get('question_order'))

    def summary(self) -> Dict[str, Any]:
        """What the GUI's profile list shows for this profile (sent by GET /api/profiles)."""
        return {'name': self.name, 'label': self.label or self.name, 'description': self.description,
                'file': self.path.name, 'valid': self.valid, 'errors': self.errors,
                'warnings': self.warnings, 'has_questions': self.has_questions}


class ProfileLibrary:
    """All the profiles in one folder, keyed by Profile.name."""

    def __init__(self, folder: Union[str, Path], validator_options: Optional[Dict[str, Any]] = None):
        """Load every profile in folder (ValueError if the folder does not exist).

        validator_options are the service settings (see service.build_validator) used to check
        each profile, so profiles are checked exactly as they will be used.
        """
        self.folder = Path(folder)
        self.validator_options = dict(validator_options or {})  # schema and extensions to check profiles with
        if not self.folder.is_dir():
            raise ValueError(f"Profile folder not found: {self.folder}")
        self.profiles: Dict[str, Profile] = {}
        self.reload()

    def reload(self) -> None:
        """(Re)read and check every *.json file in the folder, replacing the current list.

        A file that is not JSON or that the validator rejects is kept, with its errors, so the
        GUI can show why it cannot be used. Problems in question_order become warnings.
        """
        from .builder import question_order_problems
        from .service import build_validator, InputError, DEFAULT_EXTENSION_DIR  # avoid an import cycle

        profiles: Dict[str, Profile] = {}
        for path in sorted(self.folder.glob('*.json'), key=lambda p: p.name.lower()):
            profile = Profile(name=path.stem, path=path, label=path.stem)
            try:
                template = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(template, dict):
                    if isinstance(template.get('name'), str) and template['name'].strip():
                        profile.label = template['name'].strip()
                    if isinstance(template.get('description'), str) and template['description'].strip():
                        profile.description = template['description'].strip()
                validator = build_validator(template, self.validator_options)
                profile.template = template
                ext = self.validator_options.get('extension_dir') or DEFAULT_EXTENSION_DIR
                profile.warnings = question_order_problems(validator, template, str(ext) if Path(ext).is_dir() else None)
            except json.JSONDecodeError as exc:
                profile.errors = [f"Not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})."]
            except InputError as exc:
                profile.errors = exc.message.splitlines()
            profiles[profile.name] = profile
        # two files with the same friendly name are told apart by their file names
        labels: Dict[str, int] = {}
        for p in profiles.values():
            labels[p.label] = labels.get(p.label, 0) + 1
        for p in profiles.values():
            if labels[p.label] > 1:
                p.label = f"{p.label} ({p.path.name})"
        self.profiles = profiles

    def list(self) -> List[Dict[str, Any]]:
        """Summaries of all profiles, valid or not, sorted by file name."""
        return [p.summary() for p in self.profiles.values()]

    def get(self, name: Any) -> Optional[Profile]:
        """The profile with this name (file name without .json), or None. Accepts any value so
        request data can be passed in unchecked."""
        return self.profiles.get(name) if isinstance(name, str) else None
