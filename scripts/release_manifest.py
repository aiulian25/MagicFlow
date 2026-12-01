"""Build-time artifact inventory; no clock or runtime network access."""
import hashlib
import json
import os
import platform
import subprocess
from pathlib import Path

root = Path('/app')
def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()
files = {str(p.relative_to(root)): digest(p) for p in sorted(root.rglob('*'))
         if p.is_file() and '__pycache__' not in p.parts
         and p.name not in ('release-manifest.json', 'python-sbom.json')}
files['/entrypoint.sh'] = digest(Path('/entrypoint.sh'))
source_hash = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
from capabilities import detect
build_inputs = json.loads((root / 'build-inputs.json').read_text())
manifest = {
    'schema_version': 1,
    'version': os.environ['MAGICFLOW_VERSION'],
    'revision': os.environ['MAGICFLOW_REVISION'],
    'source_sha256': source_hash,
    # Mirrored out of build_inputs so it sits beside the rest of the build's
    # identity: /config reports exactly the manifest's top-level identity keys,
    # and verify-deployment.py asserts the two agree key for key.
    'package_snapshot': build_inputs.get('debian_snapshot'),
    'architecture': platform.machine(),
    'python': platform.python_version(),
    'files': files,
    'build_inputs': build_inputs,
    'system_packages': subprocess.check_output(['dpkg-query', '-W', '-f=${Package}=${Version}\n'], text=True).splitlines(),
    'capabilities': detect(),
}
(root / 'release-manifest.json').write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
(root / 'python-sbom.json').write_text(subprocess.check_output(['python3', '-m', 'pip', 'inspect'], text=True))
