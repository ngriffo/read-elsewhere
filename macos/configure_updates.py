"""Give each architecture its own signed release feed and one version source."""
import json
from pathlib import Path
import plistlib
import sys


def configure(path, architecture, config):
    if architecture not in ('arm64', 'x86_64'):
        raise ValueError('Unsupported Mac architecture')
    path = Path(path)
    info = plistlib.loads(path.read_bytes())
    info.update(CFBundleShortVersionString=config['version'], CFBundleVersion=config['build'],
        SUFeedURL='https://github.com/'+config['repository']+'/releases/latest/download/appcast-'+architecture+'.xml',
        SUPublicEDKey=config['public_key'], SUEnableAutomaticChecks=True,
        SUAutomaticallyUpdate=True, SUAllowsAutomaticUpdates=True,
        SUVerifyUpdateBeforeExtraction=True, SURequireSignedFeed=True,
        SUEnableSystemProfiling=False, SUScheduledCheckInterval=86400)
    path.write_bytes(plistlib.dumps(info))

if __name__ == '__main__':
    configure(sys.argv[1], sys.argv[2], json.loads(Path(__file__).with_name('update_config.json').read_text()))
