"""The client's own pages that show a cockpit outside the app, like in OBS (its src/lib/Telemetry/view.ts)."""

CLIENT_URL = "http://localhost:5173"
"""Where the client serves its pages on this computer (its src-tauri/src/lib.rs)."""

CLEAR_PAGES = ("/panel/", "/overlay/")
"""The see-through ones: one tile, a whole cockpit."""


def clear_page_url(path: str) -> str:
    """The address of a see-through page. ValueError for any other path: Core's API is open on the home network, and
    OBS is no browser for it."""
    if not path.startswith(CLEAR_PAGES) or ".." in path or "\\" in path:
        raise ValueError(f"Not a page of a cockpit: {path}")
    return CLIENT_URL + path
