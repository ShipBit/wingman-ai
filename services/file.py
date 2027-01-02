import atexit
import os
import shutil
import sys
import tempfile
import time
from os import makedirs, path, remove, replace
from functools import lru_cache
from platformdirs import PlatformDirs
from services.system_manager import LOCAL_VERSION

APP_NAME = "WingmanAI"
APP_AUTHOR = "ShipBit"

# Skill name of the bundled Image Generation skill, used for its generated files dir
IMAGE_GENERATION_SKILL = "ImageGeneration"

_PROMPTS_DIR = path.join(path.abspath(path.dirname(__file__)), "..", "prompts")


@lru_cache(maxsize=None)
def get_prompt(name: str) -> str:
    """Load a prompt template from the prompts/ directory.

    Args:
        name: Filename without extension, e.g. 'condense-conversation'.

    Returns:
        The prompt text with leading/trailing whitespace stripped.
    """
    filepath = path.join(_PROMPTS_DIR, f"{name}.md")
    with open(filepath, "r", encoding="utf-8") as f:
        return f.read().strip()


WAIT_SECONDS = 1.0


def ensure_dir(folder: str) -> str:
    """Create a folder with its parents. Use this instead of "create it if it
    does not exist": another thread or another Core can create it in between.

    `makedirs(exist_ok=True)` alone is not enough on Windows. It gives up when
    the folder exists but does not answer as a folder, which happened right
    after another Core had created it (WINGMAN-CORE-88).

    Raises NotADirectoryError when something else is in its place for good. It
    may be the user's, so it is named and left alone.
    """
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            makedirs(folder, exist_ok=True)
            return folder
        except OSError as error:
            file = _file_in_the_way(folder)
            if file:
                raise NotADirectoryError(
                    f"Wingman AI needs the folder '{folder}', but '{file}' is a file. "
                    "Move or rename it, then start Wingman AI again."
                ) from error
            if not isinstance(error, FileExistsError):
                raise
            if time.monotonic() >= deadline:
                raise NotADirectoryError(
                    f"Wingman AI needs the folder '{folder}'. It exists but cannot be "
                    "opened. If it is a link, the folder it leads to is not there."
                ) from error
            time.sleep(0.05)


def _file_in_the_way(folder: str) -> str | None:
    """The part of the path that is a file, if there is one."""
    current = path.abspath(folder)
    while not path.isdir(current):
        if path.isfile(current):
            return current
        parent = path.dirname(current)
        if parent == current:
            break
        current = parent
    return None


def move_into_place(source: str, target: str) -> None:
    """Give a finished copy (a file or a folder) its real name.

    Windows refuses while a virus scanner still reads what was just written,
    so this tries for a moment and copies after that.
    """
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    if path.isdir(source):
        shutil.copytree(source, target)
        shutil.rmtree(source, ignore_errors=True)
        return
    shutil.copyfile(source, target)
    try:
        remove(source)
    except OSError:
        pass  # still in use; the next copy to this target takes it over


started_by_main = getattr(sys, "frozen", False)
"""Whether this is Wingman itself: a build, or main.py, which sets it. Only then
Core works in the user's folder."""


@lru_cache(maxsize=None)
def _throwaway_dir() -> str:
    """The data folder of a script, a test or a `python -c` that imports Core. It
    ends with the process (on Windows an open log file can stay behind)."""
    folder = tempfile.mkdtemp(prefix="wingman-data-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    return folder


def _base_dir(version: str | None = None) -> str:
    """The folder of everything a user has: the one WINGMAN_DATA names, else the
    user's own for Wingman itself, else one to throw away."""
    folder = os.environ.get("WINGMAN_DATA")
    if not folder and started_by_main:
        return PlatformDirs(
            appname=APP_NAME, appauthor=APP_AUTHOR, version=version, roaming=True
        ).user_data_dir
    folder = path.abspath(folder) if folder else _throwaway_dir()
    return path.join(folder, version) if version else folder


def describe_data_folder() -> str:
    """For the first line of every log."""
    line = f"Data folder: {_base_dir()}"
    if os.environ.get("WINGMAN_DATA"):
        return f"{line} (from WINGMAN_DATA)"
    if started_by_main:
        return line
    return (
        f"{line} (temporary, because Core was not started by main.py. "
        "WINGMAN_DATA names a folder to keep)"
    )


def get_writable_dir(subdir: str = None) -> str:
    folder = _base_dir(LOCAL_VERSION.replace(".", "_"))
    return ensure_dir(path.join(folder, subdir) if subdir else folder)


def get_users_dir() -> str:
    return ensure_dir(_base_dir())


def get_custom_skills_dir() -> str:
    """Get the path to the custom skills directory.

    Unlike get_writable_dir(), this is NOT versioned - custom skills persist
    across Wingman AI updates. Location: APPDATA/WingmanAI/custom_skills/
    """
    custom_skills_path = path.join(_base_dir(), "custom_skills")
    return ensure_dir(custom_skills_path)


def get_audio_library_dir() -> str:
    """Get the path to the audio library directory.

    Unlike get_writable_dir(), this is NOT versioned - audio library persists
    across Wingman AI updates. Location: APPDATA/WingmanAI/audio_library/
    """
    audio_library_path = path.join(_base_dir(), "audio_library")
    return ensure_dir(audio_library_path)


def get_models_dir() -> str:
    """Get the path to the unified models directory.

    NOT versioned - models persist across Wingman AI updates.
    Location: APPDATA/WingmanAI/models/
    """
    models_path = path.join(_base_dir(), "models")
    return ensure_dir(models_path)


def get_pocket_tts_models_dir() -> str:
    """Get the path to the PocketTTS models directory.

    NOT versioned - models persist across Wingman AI updates.
    Location: APPDATA/WingmanAI/models/pocket-tts/
    """
    models_root = get_models_dir()
    pocket_tts_path = path.join(models_root, "pocket-tts")
    return ensure_dir(pocket_tts_path)


def get_generated_files_dir(skill_name: str) -> str:
    """Get the path to a skill's generated files directory.

    Unlike get_writable_dir(), this is NOT versioned - generated files persist
    across Wingman AI updates. Location: APPDATA/WingmanAI/generated_files/[skill_name]/

    Args:
        skill_name: The name of the skill (e.g., 'auto_screenshot', 'file_manager')

    Returns:
        The absolute path to the skill's generated files directory
    """
    generated_files_path = path.join(_base_dir(), "generated_files", skill_name)
    return ensure_dir(generated_files_path)


def get_custom_voices_dir() -> str:
    """Get the path to the custom voices directory used for PocketTTS or future cloning providers.

    Unlike get_writable_dir(), this is NOT versioned - custom voices persist
    across Wingman AI updates. Location: APPDATA/WingmanAI/custom_voices/
    """
    custom_voices_path = path.join(_base_dir(), "custom_voices")
    ensure_dir(custom_voices_path)
    _create_custom_voices_readme(custom_voices_path)
    return custom_voices_path


def get_persistent_memory_dir() -> str:
    """Get the path to the persistent memory directory.

    NOT versioned - persistent memory survives across Wingman AI updates.
    Location: APPDATA/WingmanAI/persistent_memory/
    """
    persistent_memory_path = path.join(_base_dir(), "persistent_memory")
    return ensure_dir(persistent_memory_path)


def _create_custom_voices_readme(custom_voices_path: str) -> None:
    """Create a readme file in the custom voices directory with instructions in all supported languages."""
    content = """# Voice Cloning

To clone a voice, simply put a cloning sample into this directory here and reopen the voice selection dropdown in Wingman AI afterwards. There are 2 possible formats:
- safetensor: Very fast and recommended
- wav: Slower but also possible

Voice samples should be around 30secs long and contain clean audio of the voice to clone - without any background noise or other interference.

The best wav format to clone is 22.050Hz Mono.

---

# Stimmenklonen (Deutsch)

Um eine Stimme zu klonen, lege einfach eine Klonvorlage in dieses Verzeichnis und öffne anschließend das Stimmenauswahl-Dropdown in Wingman AI erneut. Es gibt 2 mögliche Formate:
- safetensor: Sehr schnell und empfohlen
- wav: Langsamer, aber ebenfalls möglich

Stimmproben sollten ca. 30 Sekunden lang sein und sauberes Audio der zu klonenden Stimme enthalten - ohne Hintergrundgeräusche oder andere Störungen.

Das beste WAV-Format zum Klonen ist 22.050Hz Mono.

---

# Clonación de voz (Español)

Para clonar una voz, simplemente coloca una muestra de clonación en este directorio y vuelve a abrir el menú desplegable de selección de voz en Wingman AI. Hay 2 formatos posibles:
- safetensor: Muy rápido y recomendado
- wav: Más lento pero también posible

Las muestras de voz deben tener unos 30 segundos de duración y contener audio limpio de la voz a clonar, sin ruido de fondo ni otras interferencias.

El mejor formato wav para clonar es 22.050Hz Mono.

---

# Clonage vocal (Français)

Pour cloner une voix, placez simplement un échantillon de clonage dans ce répertoire et rouvrez le menu déroulant de sélection de voix dans Wingman AI. Il existe 2 formats possibles :
- safetensor : Très rapide et recommandé
- wav : Plus lent mais également possible

Les échantillons vocaux doivent durer environ 30 secondes et contenir un audio propre de la voix à cloner, sans bruit de fond ni autre interférence.

Le meilleur format wav pour le clonage est 22.050Hz Mono.
"""
    readme_path = path.join(custom_voices_path, "README.txt")
    if not path.exists(readme_path):
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write(content)


def get_generated_images_dir() -> str:
    """Where the Image Generation skill stores its images.

    Core serves them from here via GET /generated-images/{filename} so the
    WebSocket does not have to carry a multi-megabyte data URL per image.
    Location: APPDATA/WingmanAI/generated_files/ImageGeneration/
    """
    return get_generated_files_dir(IMAGE_GENERATION_SKILL)
