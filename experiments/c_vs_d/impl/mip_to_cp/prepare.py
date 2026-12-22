"""Read-only paths for the offline collection."""
from pathlib import Path


def instance_name(path):
    name = path.name
    for suffix in ('.gz', '.mps'):
        if name.lower().endswith(suffix):
            name = name[:-len(suffix)]
    return name


def preferred_models(data: Path) -> Path:
    """Prefer extracted models, unless the folder is missing or empty."""
    folder = data / 'models'
    archive = data / 'models.zip'
    if archive.is_file() and (not folder.is_dir() or not any(folder.iterdir())):
        return archive
    return folder
