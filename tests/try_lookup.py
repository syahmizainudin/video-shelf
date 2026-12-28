"""By hand: ask the real AniList or TMDB about a few titles and print what would be matched.

``python3 tests/try_lookup.py tmdb "Breaking Bad" "Battlestar Galactica (2004)"``. TMDB's API Read Access
Token is asked for without showing it, and isn't kept. Only the titles are sent. Not run by the tests.
"""

import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from videoshelf import lookup, names


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[1] not in lookup.LABELS:
        print(__doc__)
        return 2
    provider, titles = sys.argv[1], sys.argv[2:]
    key = getpass.getpass("TMDB API Read Access Token (not shown): ").strip() if provider == "tmdb" else ""
    try:
        services = lookup.Services(key, (provider,))
        shown = False
        for given in titles:
            title, year = names.tidy(given) or given, names.year_of(given)
            cands = services.search(provider, title)
            verdict, got = lookup.choose(title, year, cands)
            print(f"{given}: {verdict}" + (f", {got['title']} ({got['year']})" if got else ""))
            for c in sorted(cands, key=lambda c: -lookup.score(title, year, c))[:3]:
                print(f"    {lookup.score(title, year, c):.2f}  {c['title']} ({c['year']})  {c['url']}")
            if got and not shown:
                shown = True
                data, eps = services.details(provider, got["ref"], {1}, 0)
                found = eps.get("episodes", {})
                print(
                    f"    details: {len(data['plot'])} characters of plot, genres {', '.join(data['genres'])}"
                )
                print(f"    season 1: {len(found)} episodes, first: {found.get('1:1', {}).get('title', '-')}")
                picture = services.picture(provider, data["picture"]) if data["picture"] else None
                print(f"    poster: {f'{len(picture)} bytes' if picture else 'none'}")
    except (lookup.Paused, ValueError) as e:
        print(f"stopped: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
