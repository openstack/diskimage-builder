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

import logging
import uuid

from diskimage_builder.block_device.exception import \
    BlockDeviceSetupException
from diskimage_builder.block_device.plugin import NodeBase


logger = logging.getLogger(__name__)

# GPT partition types are identified by a GUID, as defined by the UEFI
# specification.  This is the "Linux filesystem data" type and is used
# when a partition does not specify a type.
GPT_TYPE_LINUX_FILESYSTEM = '0FC63DAF-8483-4772-8E79-3D69D8477DE4'

# Deprecated gdisk type-code aliases.  These are gdisk-specific
# shorthands derived from MBR type codes; they are not part of the GPT
# standard and are not understood by other partitioning tools.  They
# are translated to their GUID equivalent for backwards compatibility
# and will be removed in a future release.
GPT_LEGACY_TYPES = {
    '0700': 'EBD0A0A2-B9E5-4433-87C0-68B6B72699C7',  # Microsoft basic data
    '0C01': 'E3C9E316-0B5C-4DB8-817D-F92DF00215AE',  # Microsoft reserved
    '4100': '9E1A2D38-C612-4316-AA26-8B49521E5A8B',  # PowerPC PReP boot
    '8200': '0657FD6D-A4AB-43C4-84E5-0933C84B4F4F',  # Linux swap
    '8300': '0FC63DAF-8483-4772-8E79-3D69D8477DE4',  # Linux filesystem
    '8E00': 'E6D6D379-F507-44C2-A23C-238F2A3DF928',  # Linux LVM
    'EA00': 'BC13C2FF-59E6-4262-A352-B275FD6F7172',  # XBOOTLDR
    'EF00': 'C12A7328-F81F-11D2-BA4B-00A0C93EC93B',  # EFI System
    'EF01': '024DEE41-33E7-11D3-9D69-0008C781F39F',  # MBR partition scheme
    'EF02': '21686148-6449-6E6F-744E-656564454649',  # BIOS boot
    'FD00': 'A19D880F-05FC-4D3B-A006-743F0F84911E',  # Linux RAID
}


def resolve_gpt_type(value, part_name):
    """Return the canonical GUID for a GPT partition type.

    GPT partition types are GUIDs.  For backwards compatibility a small
    set of legacy gdisk type codes (e.g. ``8300``) are translated to
    their GUID equivalent, with a deprecation warning.

    :param value: partition type from the configuration
    :param part_name: partition name, used in error messages
    :returns: upper-case partition type GUID
    :raises BlockDeviceSetupException: if the value is neither a valid
        GUID nor a known legacy gdisk type code
    """
    normalised = str(value).strip().upper()
    # Historical configurations may use the gdisk "0x" prefix.
    if normalised.startswith('0X'):
        normalised = normalised[2:]

    try:
        return str(uuid.UUID(normalised)).upper()
    except ValueError:
        # Not a GUID; fall through to the legacy aliases.
        pass

    try:
        guid = GPT_LEGACY_TYPES[normalised]
    except KeyError:
        raise BlockDeviceSetupException(
            "Invalid GPT type %r for partition %r: GPT partition types "
            "must be specified as a GUID, for example %r"
            % (value, part_name, GPT_TYPE_LINUX_FILESYSTEM))

    logger.warning("Partition %r uses the deprecated gdisk type code %r; "
                   "use the GUID %r instead",
                   part_name, normalised, guid)
    return guid


class PartitionNode(NodeBase):

    flag_boot = 1
    flag_primary = 2

    def __init__(self, config, state, parent, prev_partition):

        super(PartitionNode, self).__init__(config['name'], state)

        self.base = config['base']
        self.partitioning = parent
        self.prev_partition = prev_partition

        # filter out some MBR only options for clarity
        if self.partitioning.label == 'gpt':
            if 'flags' in config and 'primary' in config['flags']:
                raise BlockDeviceSetupException(
                    "Primary flag not supported for GPT partitions")

        self.flags = set()
        if 'flags' in config:
            for f in config['flags']:
                if f == 'boot':
                    self.flags.add(self.flag_boot)
                elif f == 'primary':
                    self.flags.add(self.flag_primary)
                else:
                    raise BlockDeviceSetupException("Unknown flag: %s" % f)

        if 'size' not in config:
            raise BlockDeviceSetupException("No size in partition" % self.name)
        self.size = config['size']

        if self.partitioning.label == 'gpt':
            self.ptype = resolve_gpt_type(
                config.get('type', GPT_TYPE_LINUX_FILESYSTEM), self.name)
        elif self.partitioning.label == 'mbr':
            self.ptype = int(config['type'], 16) if 'type' in config else 0x83

    def get_flags(self):
        return self.flags

    def get_size(self):
        return self.size

    def get_type(self):
        return self.ptype

    def get_edges(self):
        edge_from = [self.base]
        edge_to = []
        if self.prev_partition is not None:
            edge_from.append(self.prev_partition.name)
        return (edge_from, edge_to)

    # These all call back to the parent "partitioning" object to do
    # the real work.  Every node calls it, but only one will succeed;
    # see the gating we do in the parent function.
    #
    # XXX: A better model here would be for the parent object to a
    # real node in the config graph, so it's create() gets called.
    # These can then just be stubs.
    def create(self):
        self.partitioning.create()

    def umount(self):
        self.partitioning.umount()

    def cleanup(self):
        self.partitioning.cleanup()
