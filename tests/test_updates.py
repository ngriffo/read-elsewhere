"""Release feeds must match the build, platform and pinned signing identity."""
import json
from pathlib import Path
import plistlib
import sys
import xml.etree.ElementTree as ET
import zipfile
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'macos'))
from configure_updates import configure
from publish_updates import feed,SPARKLE,ASSETS
CONFIG=json.loads((Path(__file__).resolve().parents[1]/'macos/update_config.json').read_text())


def archive(tmp_path,arch):
    info=tmp_path/'Info.plist'
    info.write_bytes(plistlib.dumps({'CFBundleIdentifier':'local.readelsewhere.reader'}))
    configure(info,arch,CONFIG)
    path=tmp_path/ASSETS[arch]
    with zipfile.ZipFile(path,'w') as z: z.writestr('Read Elsewhere.app/Contents/Info.plist',info.read_bytes())
    return path,plistlib.loads(info.read_bytes())

@pytest.mark.parametrize('arch', ASSETS)
def test_feed_and_bundle_match(tmp_path,arch):
    path,info=archive(tmp_path,arch)
    xml=ET.fromstring(feed(CONFIG,arch,path,'test-signature'))
    enclosure=xml.find('channel/item/enclosure')
    assert enclosure.get('url').endswith('/v'+CONFIG['version']+'/'+ASSETS[arch])
    assert enclosure.get('length')==str(path.stat().st_size)
    assert xml.find('channel/item/{'+SPARKLE+'}version').text==CONFIG['build']
    assert info['SURequireSignedFeed'] and info['SUVerifyUpdateBeforeExtraction']
    assert info['SUAutomaticallyUpdate'] and info['SUEnableAutomaticChecks']
    assert not info['SUEnableSystemProfiling']

@pytest.mark.parametrize('field,value',[('build','9999'),('version','0.0'),('public_key','wrong-key')])
def test_reject_mismatched_release(tmp_path,field,value):
    path,_=archive(tmp_path,'arm64')
    with pytest.raises(ValueError): feed(dict(CONFIG,**{field:value}),'arm64',path,'signature')


def test_reject_wrong_architecture(tmp_path):
    path,_=archive(tmp_path,'arm64')
    with pytest.raises(ValueError,match='architecture'):feed(CONFIG,'x86_64',path,'signature')


@pytest.mark.parametrize('arch', ['x86_64', 'other'])
def test_reject_unsupported_architecture(tmp_path, arch):
    with pytest.raises(ValueError): configure(tmp_path/'unused',arch,CONFIG)


def test_server_and_bundle_version_agree():
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'app'))
    from server import VERSION
    assert VERSION==CONFIG['version']
