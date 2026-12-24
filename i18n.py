"""English and French: texts, plurals, dates and amounts."""
from __future__ import annotations

import re
from datetime import date, datetime

LANGUAGES = {"en": "English", "fr": "Français"}
MONTHS = {
    "en": "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(),
    "fr": "janv. févr. mars avr. mai juin juil. août sept. oct. nov. déc.".split(),
}
FRENCH_SPACE = re.compile(r"(?<=«) | (?=[»:;!?])")  # these signs never stand alone at the end or at the start of a line


class Language:
    """Gives the words of one language. `texts` holds one (English, French) pair per key."""

    def __init__(self, texts: dict[str, tuple[str, str]], code: str):
        self.texts, self.code = texts, code
        self._index = list(LANGUAGES).index(code)

    def __call__(self, key: str, **values) -> str:
        text = self.texts[key][self._index]
        if self.code == "fr":
            text = FRENCH_SPACE.sub("\u00a0", text)
        return text.format(**values) if values else text

    def count(self, key: str, n: int, **values) -> str:
        """Texts written "one|many": French uses the plural from 2, English for all but 1."""
        one, many = self(key).split("|")
        plural = n >= 2 if self.code == "fr" else n != 1
        return (many if plural else one).format(n=self.number(n), **values)

    def number(self, value: float, places: int = 0) -> str:
        text = f"{value:,.{places}f}"
        return text.replace(",", "\u00a0").replace(".", ",") if self.code == "fr" else text

    def money(self, cents: int) -> str:
        sign, amount = "-" if cents < 0 else "", self.number(abs(cents) / 100, 2)
        return f"{sign}{amount}\u00a0€" if self.code == "fr" else f"{sign}€{amount}"

    def day(self, value: date | str, year: bool = True) -> str:
        d = date.fromisoformat(value[:10]) if isinstance(value, str) else value
        number = "1er" if self.code == "fr" and d.day == 1 else d.day
        return f"{number} {MONTHS[self.code][d.month - 1]}" + (f" {d.year}" if year else "")

    def moment(self, value: datetime | str) -> str:
        d = datetime.fromisoformat(value) if isinstance(value, str) else value
        joint = ", " if self.code == "en" else " à "
        return f"{self.day(d.date())}{joint}{d:%H:%M}"


def choose(req) -> str:
    """The language asked in the address, then the one used before, then the browser's."""
    asked = req.query.get("lang")
    if asked in LANGUAGES:
        req.session["lang"] = asked
    if req.session.get("lang") in LANGUAGES:
        return req.session["lang"]
    return "fr" if req.header("Accept-Language").lower().startswith("fr") else "en"
