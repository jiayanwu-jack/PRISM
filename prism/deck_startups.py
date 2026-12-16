"""Link pitch decks to the startups in Matching, by startup ID or exact startup name."""
import re
import unicodedata

from prism.matching import CATEGORIES

NOT_LINKED = '-'  # Saved when an organiser decides that a deck belongs to no startup in Matching.


def words(value):
    """Lower-case words and numbers only, so spaces, dashes and underscores in file names are equal."""
    return tuple(re.findall(r'[^\W_]+', unicodedata.normalize('NFKC', str(value)).casefold()))


class Startups:
    """Startups from Matching, found by the text in a deck's file name."""

    def __init__(self, rows=()):
        self.by_id = {row['startup_id']: row for row in rows}
        self._ids, self._names = self._index('startup_id'), self._index('startup_name')
        self._longest = max(map(len, self._ids), default=0)

    def __bool__(self):
        return bool(self.by_id)

    def _index(self, field):
        """Values shared by two startups identify neither of them."""
        found = {}
        for key, row in self.by_id.items():
            if value := words(row[field]):
                found[value] = None if value in found else key
        return found

    def _id_in(self, text):
        parts, found = words(text), set()
        for start in range(len(parts)):
            for end in range(start + 1, min(len(parts), start + self._longest) + 1):
                key = self._ids.get(parts[start:end])
                # A plain number is only an ID at the start of a name: "12 TideSense", not "Pitch deck 12".
                if key and (start == 0 or not ''.join(parts[start:end]).isdigit()):
                    found.add(key)
        return found.pop() if len(found) == 1 else ''

    def find(self, file_name, startup_name='', folder=''):
        """The startup ID in the file name, then in its folder's name; then an exact startup name."""
        stem = re.sub(r'\.pdf$', '', file_name.strip(), flags=re.I)
        for text in (stem, folder):
            if key := self._id_in(text):
                return key
        for text in (stem, folder, startup_name):
            if key := self._names.get(words(text)):
                return key
        return ''

    def category(self, key):
        return CATEGORIES.get(self.by_id[key]['revenue_group'], '') if key in self.by_id else ''

    def label(self, key):
        return f'{key} · {self.by_id[key]["startup_name"]}' if key in self.by_id else key
