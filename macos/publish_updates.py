"""Build signed architecture-specific feeds from already tested release ZIPs."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import xml.etree.ElementTree as ET
import zipfile

SPARKLE = 'http://www.andymatuschak.org/xml-namespaces/sparkle'
ET.register_namespace('sparkle', SPARKLE)
ASSETS = {'arm64': 'Read.Elsewhere-macOS.zip', 'x86_64': 'Read.Elsewhere-Intel-macOS.zip'}


def feed(config, architecture, archive, signature):
    with zipfile.ZipFile(archive) as z:
        info = plistlib.loads(z.read('Read Elsewhere.app/Contents/Info.plist'))
    for key, expected in [('CFBundleVersion', config['build']), ('CFBundleShortVersionString', config['version']),
                          ('SUPublicEDKey', config['public_key']), ('CFBundleIdentifier', 'local.readelsewhere.reader')]:
        if info.get(key) != expected:
            raise ValueError('Archive does not match release configuration: '+key)
    if not info.get('SUFeedURL', '').endswith('/appcast-'+architecture+'.xml'):
        raise ValueError('Archive has the wrong architecture feed')
    root = ET.Element('rss', version='2.0')
    channel = ET.SubElement(root, 'channel')
    ET.SubElement(channel, 'title').text = 'Read Elsewhere'
    item = ET.SubElement(channel, 'item')
    ET.SubElement(item, 'title').text = 'Read Elsewhere '+config['version']
    ET.SubElement(item, '{'+SPARKLE+'}version').text = config['build']
    ET.SubElement(item, '{'+SPARKLE+'}shortVersionString').text = config['version']
    ET.SubElement(item, '{'+SPARKLE+'}minimumSystemVersion').text = '11.3'
    ET.SubElement(item, 'enclosure', {
        'url': 'https://github.com/'+config['repository']+'/releases/download/v'+config['version']+'/'+ASSETS[architecture],
        'length': str(Path(archive).stat().st_size), 'type': 'application/octet-stream',
        '{'+SPARKLE+'}edSignature': signature})
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('directory', type=Path)
    parser.add_argument('--sparkle', type=Path, required=True)
    parser.add_argument('--verifier', type=Path, required=True)
    args=parser.parse_args()
    config=json.loads(Path(__file__).with_name('update_config.json').read_text())
    secret=os.environ.get('SPARKLE_PRIVATE_KEY')
    base=[str(args.sparkle/'bin/sign_update')]
    base += ['--ed-key-file', '-'] if secret else ['--account', 'read-elsewhere']
    def sign(arguments):
        return subprocess.check_output(base+arguments, input=secret, text=True).strip()
    for arch, name in ASSETS.items():
        archive=args.directory/name
        signature=sign(['-p', str(archive)])
        subprocess.run([str(args.verifier), config['public_key'], signature, str(archive)], check=True)
        target=args.directory/('appcast-'+arch+'.xml')
        target.write_bytes(feed(config,arch,archive,signature))
        sign([str(target)])
        sign(['--verify', str(target)])
        print('Verified signed archive and feed:', arch)

if __name__ == '__main__':
    main()
