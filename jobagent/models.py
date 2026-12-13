from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime

from .textutil import normalize


@dataclass
class Job:
    source: str
    source_id: str
    title: str
    company: str = ""
    location: str = ""
    url: str = ""
    description: str = ""
    remote: bool = False
    posted_at: datetime | None = None
    apply_email: str = ""
    # True when only a teaser is available (e.g. job-alert emails, Adzuna snippets)
    partial: bool = False
    extra_urls: list[str] = field(default_factory=list)

    @property
    def dedupe_key(self) -> str:
        """Same job posted on several boards collapses to one key."""
        city = normalize(self.location).split(" ")[0] if self.location else ""
        basis = f"{normalize(self.company)}|{normalize(self.title)}|{city}"
        return hashlib.sha1(basis.encode()).hexdigest()[:16]

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.company}\n{self.location}\n{self.description}"
