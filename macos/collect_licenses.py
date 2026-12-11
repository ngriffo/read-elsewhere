"""Bundle license files from the build environment, plus ReadElsewhere source."""
import importlib.metadata
from pathlib import Path
import shutil
import sys
import sysconfig

resources = Path(sys.argv[1])
source = Path(sys.argv[2])
licenses = resources / 'Licenses'
licenses.mkdir(parents=True, exist_ok=True)
for distribution in importlib.metadata.distributions():
    name = distribution.metadata.get('Name', 'unknown')
    for item in distribution.files or []:
        if not any(term in item.name.lower() for term in ('license', 'copying', 'notice')):
            continue
        if '.dist-info' not in str(item) and name.lower() != 'pymupdf':
            continue
        path = Path(distribution.locate_file(item))
        if path.is_file():
            target = licenses / name / str(item).replace('..', '_').lstrip('/')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
source_destination = resources / 'Source'
source_destination.mkdir(exist_ok=True)
for pattern in ('*.py', '*.swift', '*.md', '*.txt', '*.sh', '*.command', 'LICENSE*', 'COPYING*'):
    for path in source.glob(pattern):
        if path.is_file():
            shutil.copy2(path, source_destination / path.name)
for directory in ('app', 'macos', 'tests'):
    path = source / directory
    if path.is_dir():
        shutil.copytree(path, source_destination / directory, dirs_exist_ok=True, ignore=shutil.ignore_patterns('__pycache__', '.pytest_cache', '*.pyc'))

python_license = Path(sysconfig.get_path("stdlib")) / "LICENSE.txt"
if python_license.is_file():
    shutil.copy2(python_license, licenses / "Python-LICENSE.txt")
