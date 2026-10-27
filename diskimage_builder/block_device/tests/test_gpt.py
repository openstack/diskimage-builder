# Licensed under the Apache License, Version 2.0 (the "License"); you may
# not use this file except in compliance with the License. You may obtain
# a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
# License for the specific language governing permissions and limitations
# under the License.

import fixtures
import glob
import logging
import os
import uuid
from unittest import mock

import yaml

import diskimage_builder.block_device.tests.test_config as tc

from diskimage_builder.block_device.blockdevice import BlockDeviceState
from diskimage_builder.block_device.config import config_tree_to_graph
from diskimage_builder.block_device.config import create_graph
from diskimage_builder.block_device.exception import \
    BlockDeviceSetupException
from diskimage_builder.block_device.level0.localloop import image_create
from diskimage_builder.block_device.level1.partition import GPT_LEGACY_TYPES
from diskimage_builder.block_device.level1.partition import \
    GPT_TYPE_LINUX_FILESYSTEM
from diskimage_builder.block_device.level1.partition import PartitionNode
from diskimage_builder.block_device.level1.partition import resolve_gpt_type

logger = logging.getLogger(__name__)


class TestGPTTypes(tc.TestBase):
    """Tests for GPT partition type GUID resolution"""

    def test_guid_passthrough(self):
        self.assertEqual(
            'C12A7328-F81F-11D2-BA4B-00A0C93EC93B',
            resolve_gpt_type('C12A7328-F81F-11D2-BA4B-00A0C93EC93B', 'ESP'))

    def test_guid_normalised(self):
        # GUIDs are case insensitive and are normalised to upper case
        self.assertEqual(
            GPT_TYPE_LINUX_FILESYSTEM,
            resolve_gpt_type('0fc63daf-8483-4772-8e79-3d69d8477de4',
                             'root'))

    def test_legacy_codes(self):
        for code, guid in GPT_LEGACY_TYPES.items():
            with self.assertLogs(
                    'diskimage_builder.block_device.level1.partition',
                    level='WARNING') as logs:
                self.assertEqual(guid, resolve_gpt_type(code, 'part'))
            self.assertIn('deprecated gdisk type code', logs.output[0])

    def test_legacy_code_with_0x_prefix(self):
        with self.assertLogs(
                'diskimage_builder.block_device.level1.partition',
                level='WARNING'):
            self.assertEqual(
                '9E1A2D38-C612-4316-AA26-8B49521E5A8B',
                resolve_gpt_type('0x4100', 'boot'))

    def test_legacy_table_is_small(self):
        # Pin the compatibility table: adding entries (or letting it grow
        # back into the full gdisk table) should require a deliberate change.
        self.assertEqual(
            {'0700', '0C01', '4100', '8200', '8300', '8E00', 'EA00',
             'EF00', 'EF01', 'EF02', 'FD00'},
            set(GPT_LEGACY_TYPES))

    def test_unknown_type(self):
        e = self.assertRaises(BlockDeviceSetupException,
                              resolve_gpt_type, '9999', 'part')
        self.assertIn("must be specified as a GUID", str(e))
        self.assertIn(GPT_TYPE_LINUX_FILESYSTEM, str(e))

    def test_default_gpt_type(self):
        # A GPT partition without an explicit type uses the Linux
        # filesystem data GUID.
        partitioning = mock.Mock()
        partitioning.label = 'gpt'
        node = PartitionNode({'name': 'root', 'base': 'image0',
                              'size': '1GiB'}, {}, partitioning, None)
        self.assertEqual(GPT_TYPE_LINUX_FILESYSTEM, node.get_type())

    def test_default_mbr_type(self):
        partitioning = mock.Mock()
        partitioning.label = 'mbr'
        node = PartitionNode({'name': 'root', 'base': 'image0',
                              'size': '1GiB'}, {}, partitioning, None)
        self.assertEqual(0x83, node.get_type())

    def test_element_configs_use_guid_types(self):
        """Shipped element configurations must not use deprecated codes"""
        elements = os.path.abspath(
            os.path.join(os.path.dirname(__file__), '..', '..', 'elements'))
        paths = sorted(glob.glob(
            os.path.join(elements, '*', 'block-device*.yaml')))
        self.assertTrue(paths)
        for path in paths:
            with open(path) as f:
                tree = yaml.safe_load(f)
            for entry in tree:
                partitioning = entry.get('partitioning', {})
                if partitioning.get('label') != 'gpt':
                    continue
                for part in partitioning.get('partitions', []):
                    if 'type' not in part:
                        continue
                    with self.subTest(path=path, part=part['name']):
                        # uuid.UUID raises ValueError for a legacy gdisk
                        # type code.
                        uuid.UUID(str(part['type']))


class TestGPT(tc.TestGraphGeneration):

    @mock.patch('diskimage_builder.block_device.level1.partitioning.exec_sudo')
    def test_gpt_efi(self, mock_exec_sudo):
        # Test the command-sequence for a GPT/EFI partition setup.  The
        # config uses the deprecated gdisk type codes, which are
        # translated to their GUID equivalents.
        tree = self.load_config_file('gpt_efi.yaml')
        config = config_tree_to_graph(tree)

        state = BlockDeviceState()

        graph, call_order = create_graph(config, self.fake_default_config,
                                         state)

        # Create a fake temp backing file (we check the size of it,
        # etc).
        # TODO(ianw): exec_sudo is generically mocked out, thus the
        # actual creation is mocked out ... but we could do this
        # without root and use parted to create the partitions on this
        # for slightly better testing.  An exercise for another day...
        self.tmp_dir = fixtures.TempDir()
        self.useFixture(self.tmp_dir)
        self.image_path = os.path.join(self.tmp_dir.path, "image.raw")
        # should be sparse...
        image_create(self.image_path, 1024 * 1024 * 1024)
        logger.debug("Temp image in %s", self.image_path)

        # Fake state for the loopback device
        state['blockdev'] = {}
        state['blockdev']['image0'] = {}
        state['blockdev']['image0']['image'] = self.image_path
        state['blockdev']['image0']['device'] = "/dev/loopX"

        for node in call_order:
            if isinstance(node, PartitionNode):
                node.create()

        # check the sgdisk call looks right; the deprecated type codes
        # from the config have been translated to GUIDs
        sgdisk_cmd = ['sgdisk', '/dev/loopX',
                      '-n', '1:0:+8M',
                      '-t', '1:C12A7328-F81F-11D2-BA4B-00A0C93EC93B',
                      '-c', '1:ESP',
                      '-n', '2:0:+8M',
                      '-t', '2:21686148-6449-6E6F-744E-656564454649',
                      '-c', '2:BSP',
                      '-n', '3:0:+1006M',
                      '-t', '3:0FC63DAF-8483-4772-8E79-3D69D8477DE4',
                      '-c', '3:Root Part']
        cmd_sequence = [
            mock.call(sgdisk_cmd),
            mock.call(['sync']),
            mock.call(['kpartx', '-uvs', '/dev/loopX'])
        ]
        self.assertEqual(mock_exec_sudo.call_count, len(cmd_sequence))
        mock_exec_sudo.assert_has_calls(cmd_sequence)

        # Check two new partitions appear in state correctly
        self.assertDictEqual(state['blockdev']['ESP'],
                             {'device': '/dev/mapper/loopXp1'})
        self.assertDictEqual(state['blockdev']['BSP'],
                             {'device': '/dev/mapper/loopXp2'})
        self.assertDictEqual(state['blockdev']['Root Part'],
                             {'device': '/dev/mapper/loopXp3'})
