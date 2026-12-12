"""AOSP liblp（super 分区的逻辑分区元数据）的纯 Python 读写。

格式依据 AOSP system/core/fs_mgr/liblp/include/liblp/metadata_format.h，行为对照 liblp 的
reader.cpp / writer.cpp / builder.cpp / utility.cpp（校验顺序、偏移、对齐和首次适配分配）。

磁盘布局（扇区 = 512 字节）::

    0                       保留 4096 字节（LP_PARTITION_RESERVED_BYTES）
    4096                    几何区主副本（4096 字节，结构体 52 字节，其余为 0）
    8192                    几何区备份
    12288                   主元数据槽 0..N-1，每槽 metadata_max_size 字节
    12288 + max*N           备份元数据槽 0..N-1
    first_logical_sector    逻辑分区数据（MetadataBuilder::Init：上面的总和按 alignment 向上取整）

只有标准库，Python 3.9 可用。这里不和任何设备通信，只读写镜像文件。

和 liblp 的已知差别（都不影响别的实现读取）：
- write_metadata 把每个槽补零写满 metadata_max_size（liblp 的 UpdatePartitionTable 只写有效字节）。
  这样“加分区再删掉”之后元数据区逐字节回到原样。
- 写之前额外检查 extent 互不重叠（liblp 只检查越界）。
- add_partition 是原子的：空间不够时不留下 0 字节的分区。
- 分区名只接受 [a-zA-Z0-9_-]（liblp 本身只要求非空、不超过 36 字节）。
"""
import contextlib
import copy as _copy
import errno
import hashlib
import io
import json
import os
import re
import struct
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

__all__ = [
    "LpError", "SECTOR", "Geometry", "Extent", "Partition", "Group", "BlockDevice", "Metadata",
    "read_geometry", "read_metadata", "write_metadata", "new_metadata", "create_super", "write_image",
    "read_partition", "write_partition", "zero_ranges", "metadata_slot_digests",
    "serialize_geometry", "serialize_metadata", "parse_metadata_blob",
    "primary_metadata_offset", "backup_metadata_offset", "total_metadata_size", "dump_text", "dump_dict",
]

SECTOR = 512

LP_PARTITION_RESERVED_BYTES = 4096
LP_METADATA_GEOMETRY_MAGIC = 0x616C4467
LP_METADATA_GEOMETRY_SIZE = 4096
LP_METADATA_HEADER_MAGIC = 0x414C5030
LP_METADATA_MAJOR_VERSION = 10
LP_METADATA_MINOR_VERSION_MIN = 0
LP_METADATA_MINOR_VERSION_MAX = 2
LP_METADATA_VERSION_FOR_UPDATED_ATTR = 1
LP_METADATA_VERSION_FOR_EXPANDED_HEADER = 2

ATTR_NONE = 0
ATTR_READONLY = 1 << 0
ATTR_SLOT_SUFFIXED = 1 << 1
ATTR_UPDATED = 1 << 2
ATTR_DISABLED = 1 << 3
ATTR_MASK_V0 = ATTR_READONLY | ATTR_SLOT_SUFFIXED
ATTR_MASK_V1 = ATTR_UPDATED | ATTR_DISABLED
ATTR_MASK = ATTR_MASK_V0 | ATTR_MASK_V1

HEADER_FLAG_VIRTUAL_AB_DEVICE = 0x1
HEADER_FLAG_OVERLAYS_ACTIVE = 0x2
GROUP_SLOT_SUFFIXED = 1 << 0
BLOCK_DEVICE_SLOT_SUFFIXED = 1 << 0

TARGET_LINEAR = 0
TARGET_ZERO = 1

DEFAULT_GROUP = "default"
DEFAULT_SUPER_NAME = "super"
DEFAULT_ALIGNMENT = 1024 * 1024
NAME_LEN = 36

_GEOMETRY = struct.Struct("<II32sIII")                 # 52
_HEADER_V1_0 = struct.Struct("<IHHI32sI32s" + "III" * 4)  # 128
_PARTITION = struct.Struct("<36sIIII")                 # 52
_EXTENT = struct.Struct("<QIQI")                       # 24
_GROUP = struct.Struct("<36sIQ")                       # 48
_BLOCK_DEVICE = struct.Struct("<QIIQ36sI")             # 64
HEADER_SIZE_V1_0 = 128
HEADER_SIZE_V1_2 = 256
assert _GEOMETRY.size == 52 and _HEADER_V1_0.size == 128 and _PARTITION.size == 52
assert _EXTENT.size == 24 and _GROUP.size == 48 and _BLOCK_DEVICE.size == 64

_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_CHUNK = 1024 * 1024
_ZERO_CHUNK = bytes(_CHUNK)


class LpError(Exception):
    """super 元数据无效，或者请求的修改做不了（信息尽量沿用 liblp 的英文原文，便于对照）。"""


# ---------------------------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------------------------

@dataclass
class Geometry:
    metadata_max_size: int
    metadata_slot_count: int
    logical_block_size: int


@dataclass
class Extent:
    num_sectors: int
    target_type: int = TARGET_LINEAR
    target_data: int = 0        # LINEAR：块设备上的起始扇区
    target_source: int = 0      # LINEAR：块设备表下标

    @property
    def end_sector(self):
        return self.target_data + self.num_sectors

    def as_tuple(self):
        return (self.num_sectors, self.target_type, self.target_data, self.target_source)


@dataclass
class Partition:
    name: str
    attributes: int = 0
    group_name: str = DEFAULT_GROUP
    extents: List[Extent] = field(default_factory=list)

    @property
    def num_sectors(self):
        return sum(e.num_sectors for e in self.extents)

    @property
    def size(self):
        return self.num_sectors * SECTOR


@dataclass
class Group:
    name: str
    flags: int = 0
    maximum_size: int = 0       # 0 = 不限


@dataclass
class BlockDevice:
    first_logical_sector: int
    alignment: int
    alignment_offset: int
    size: int
    partition_name: str = DEFAULT_SUPER_NAME
    flags: int = 0


def _align_to(base, alignment):
    """liblp utility.h 的 AlignTo(base, alignment)：向上取整到 alignment 的倍数（alignment 为 0 时原样返回）。
    现在的 liblp 在分配时不看块设备的 alignment_offset（MetadataBuilder::AlignSector 和 Init 只用 alignment；
    alignment_offset 只是存在表里的一个字段），这里与它一致。"""
    if not alignment:
        return base
    rem = base % alignment
    return base if rem == 0 else base + (alignment - rem)


def primary_metadata_offset(geometry, slot):
    """liblp GetPrimaryMetadataOffset。"""
    return LP_PARTITION_RESERVED_BYTES + LP_METADATA_GEOMETRY_SIZE * 2 + geometry.metadata_max_size * slot


def backup_metadata_offset(geometry, slot):
    """liblp GetBackupMetadataOffset。"""
    return (LP_PARTITION_RESERVED_BYTES + LP_METADATA_GEOMETRY_SIZE * 2 +
            geometry.metadata_max_size * geometry.metadata_slot_count + geometry.metadata_max_size * slot)


def total_metadata_size(metadata_max_size, metadata_slot_count):
    """liblp GetTotalMetadataSize：保留区 + (几何区 + 全部槽) × 2。"""
    return LP_PARTITION_RESERVED_BYTES + (LP_METADATA_GEOMETRY_SIZE + metadata_max_size * metadata_slot_count) * 2


@dataclass
class Metadata:
    geometry: Geometry
    major: int = LP_METADATA_MAJOR_VERSION
    minor: int = LP_METADATA_MINOR_VERSION_MIN
    header_flags: int = 0
    partitions: List[Partition] = field(default_factory=list)
    groups: List[Group] = field(default_factory=list)
    block_devices: List[BlockDevice] = field(default_factory=list)
    # 读出来的是哪一份（"primary" / "backup" / "new"），以及读的时候的提示；不参与相等比较
    source: str = field(default="new", compare=False)
    warnings: List[str] = field(default_factory=list, compare=False)

    # ---- 查询 ----
    @property
    def super_device(self):
        if not self.block_devices:
            raise LpError("Metadata does not specify a super device.")
        return self.block_devices[0]

    @property
    def device_size(self):
        return self.super_device.size

    def find(self, name) -> Optional[Partition]:
        for p in self.partitions:
            if p.name == name:
                return p
        return None

    def find_group(self, name) -> Optional[Group]:
        for g in self.groups:
            if g.name == name:
                return g
        return None

    def _get(self, name) -> Partition:
        p = self.find(name)
        if p is None:
            raise LpError("Could not find partition: %s" % name)
        return p

    def partition_size(self, name) -> int:
        """分区大小（字节）。"""
        return self._get(name).size

    def group_size(self, group_name) -> int:
        """liblp TotalSizeOfGroup：组里全部分区的大小之和（字节）。"""
        return sum(p.size for p in self.partitions if p.group_name == group_name)

    def used_sectors(self) -> int:
        """全部 LINEAR extent 占用的扇区数。"""
        return sum(e.num_sectors for p in self.partitions for e in p.extents if e.target_type == TARGET_LINEAR)

    def _align_sector(self, device, sector):
        """liblp MetadataBuilder::AlignSector：只按 device.alignment 对齐（不看 alignment_offset），再取整到扇区。"""
        return _align_to(_align_to(sector * SECTOR, device.alignment), SECTOR) // SECTOR

    def _free_regions_ex(self):
        """liblp MetadataBuilder::GetFreeRegions，带块设备下标：[(device_index, start, end)]（end 不含）。"""
        per_device = [[] for _ in self.block_devices]
        for p in self.partitions:
            for e in p.extents:
                if e.target_type != TARGET_LINEAR:
                    continue
                if e.target_source >= len(per_device):
                    raise LpError("Extent has invalid block device.")
                per_device[e.target_source].append((e.target_data, e.end_sector))
        out = []
        for i, device in enumerate(self.block_devices):
            first = device.first_logical_sector
            last = device.size // SECTOR
            ivs = per_device[i] + [(first, first), (last, last)]
            ivs.sort()
            for j in range(1, len(ivs)):
                prev_end, cur_start = ivs[j - 1][1], ivs[j][0]
                if prev_end >= cur_start:
                    continue                          # 两个 extent 之间没有空隙
                aligned = self._align_sector(device, prev_end)
                if aligned >= cur_start:
                    continue                          # 对齐之后这段用不了
                out.append((i, aligned, cur_start))
        return out

    def free_regions(self) -> List[Tuple[int, int]]:
        """空闲区 [(起始扇区, 扇区数)]，规则同 liblp GetFreeRegions：从 first_logical_sector 起，
        每段的起点按块设备的 alignment 向上对齐；尾部不足一个逻辑块的零头去掉（GrowPartition 也不用它）。
        多块设备（retrofit）时各设备的结果依次排列；要区分设备用 _free_regions_ex()。"""
        spb = self.geometry.logical_block_size // SECTOR
        out = []
        for _dev, start, end in self._free_regions_ex():
            n = ((end - start) // spb) * spb
            if n:
                out.append((start, n))
        return out

    def free_bytes(self) -> int:
        """按上面的规则还能分配的字节数（忽略组上限）。"""
        return sum(n for _s, n in self.free_regions()) * SECTOR

    def byte_ranges(self, name) -> List[Tuple[int, int]]:
        """分区在 super 设备里的字节区间 [(偏移, 长度)]，按分区内的先后顺序。只支持单块设备上的 LINEAR extent。"""
        out = []
        for e in self._get(name).extents:
            if e.target_type != TARGET_LINEAR:
                raise LpError("Partition %s has a non-linear extent." % name)
            if e.target_source != 0:
                raise LpError("Partition %s has an extent outside the super device." % name)
            out.append((e.target_data * SECTOR, e.num_sectors * SECTOR))
        return out

    def table(self, sort=False):
        """可直接比较的分区表描述：[(名字, 属性, 组, 字节数, ((扇区数, 类型, 起始扇区, 设备下标), ...))]。
        默认保持表里的顺序；sort=True 按名字排序（不关心顺序的比较）。"""
        rows = [(p.name, p.attributes, p.group_name, p.size, tuple(e.as_tuple() for e in p.extents))
                for p in self.partitions]
        return sorted(rows) if sort else rows

    def copy(self) -> "Metadata":
        return _copy.deepcopy(self)

    # ---- 修改 ----
    def add_group(self, name, maximum_size=0, flags=0) -> Group:
        """liblp MetadataBuilder::AddGroup。"""
        _check_name(name, "Partition group")
        if self.find_group(name):
            raise LpError("Group already exists: %s" % name)
        g = Group(name, flags, maximum_size)
        self.groups.append(g)
        return g

    def add_partition(self, name, size_bytes, group=DEFAULT_GROUP, attributes=0) -> Partition:
        """liblp AddPartition + ResizePartition（fastbootd 的 create-logical-partition 就是这两步）。失败时不改动表。"""
        _check_name(name, "Partition")
        if size_bytes < 0:
            raise LpError("Invalid partition size: %d" % size_bytes)
        if attributes & ~ATTR_MASK:
            raise LpError("Partition %s has invalid attribute set." % name)
        if self.find(name):
            raise LpError("Attempting to create duplication partition with name: %s" % name)
        if not self.find_group(group):
            raise LpError("Could not find partition group: %s" % group)
        p = Partition(name, attributes, group, [])
        self.partitions.append(p)
        try:
            self._resize(p, size_bytes)
        except LpError:
            self.partitions.remove(p)
            raise
        return p

    def remove_partition(self, name) -> None:
        """liblp RemovePartition（名字不存在时报错；liblp 本身是静默忽略，fastbootd 在外面检查）。"""
        self.partitions.remove(self._get(name))

    def resize_partition(self, name, size_bytes) -> Partition:
        """liblp ResizePartition：大小按逻辑块向上取整；变大走 GrowPartition，变小从最后一个 extent 往前裁。"""
        if size_bytes < 0:
            raise LpError("Invalid partition size: %d" % size_bytes)
        p = self._get(name)
        self._resize(p, size_bytes)
        return p

    def _resize(self, p, requested_size):
        aligned_size = _align_to(requested_size, self.geometry.logical_block_size)
        old_size = p.size
        if aligned_size > old_size:
            group = self.find_group(p.group_name)
            if group is None:
                raise LpError("Could not find partition group: %s" % p.group_name)
            space_needed = aligned_size - old_size
            if group.maximum_size > 0:
                group_size = self.group_size(group.name)
                if group_size >= group.maximum_size or (group.maximum_size - group_size) < space_needed:
                    raise LpError("Partition %s is part of group %s which does not have enough space free "
                                  "(%d requested, %d used out of %d)"
                                  % (p.name, group.name, space_needed, group_size, group.maximum_size))
            self._grow(p, aligned_size)
        elif aligned_size < old_size:
            self._shrink(p, aligned_size)

    def _is_any_region_allocated(self, device_index, start, end):
        for p in self.partitions:
            for e in p.extents:
                if e.target_type == TARGET_LINEAR and e.target_source == device_index \
                        and e.target_data < end and start < e.end_sector:
                    return True
        return False

    def _grow(self, p, aligned_size):
        """liblp MetadataBuilder::GrowPartition（不含 retrofit/非 Virtual A/B 设备的“对半分 super”策略）。"""
        sectors_needed = (aligned_size - p.size) // SECTOR
        spb = self.geometry.logical_block_size // SECTOR
        free = self._free_regions_ex()
        new_extents = []
        # 最后一个 extent 没有结束在对齐边界上时，先把它到下一个对齐点之间的空当用掉（ExtendFinalExtent）
        if p.extents and p.extents[-1].target_type == TARGET_LINEAR:
            last = p.extents[-1]
            device = self.block_devices[last.target_source]
            next_aligned = self._align_sector(device, last.end_sector)
            if last.end_sector != next_aligned:
                n = min(next_aligned - last.end_sector, sectors_needed)
                start, end = last.end_sector, last.end_sector + n
                covered = any(d == last.target_source and s < end and start < e for d, s, e in free)
                if n and not covered and end <= device.size // SECTOR \
                        and not self._is_any_region_allocated(last.target_source, start, end):
                    new_extents.append(Extent(n, TARGET_LINEAR, start, last.target_source))
                    sectors_needed -= n
        for dev, start, end in free:
            if not sectors_needed:
                break
            length = ((end - start) // spb) * spb       # 不是逻辑块整数倍的零头不用
            if not length:
                continue
            n = min(sectors_needed, length)
            new_extents.append(Extent(n, TARGET_LINEAR, start, dev))
            sectors_needed -= n
        if sectors_needed:
            raise LpError("Not enough free space to expand partition: %s" % p.name)
        for e in new_extents:
            _add_extent(p, e)

    @staticmethod
    def _shrink(p, aligned_size):
        """liblp Partition::ShrinkTo。"""
        if aligned_size == 0:
            p.extents = []
            return
        to_remove = (p.size - aligned_size) // SECTOR
        while to_remove:
            e = p.extents[-1]
            if e.num_sectors > to_remove:
                e.num_sectors -= to_remove
                break
            to_remove -= e.num_sectors
            p.extents.pop()

    # ---- 校验 ----
    def validate(self):
        """写之前的检查（liblp ValidateAndSerializeMetadata 的内容 + extent 不重叠）。"""
        g = self.geometry
        if g.metadata_slot_count == 0:
            raise LpError("Logical partition metadata has invalid slot count.")
        if g.metadata_max_size % SECTOR != 0:
            raise LpError("Metadata max size is not sector-aligned.")
        if g.logical_block_size == 0 or g.logical_block_size % SECTOR != 0:
            raise LpError("Logical block size is not sector-aligned.")
        sup = self.super_device
        reserved = total_metadata_size(g.metadata_max_size, g.metadata_slot_count)
        if reserved > sup.first_logical_sector * SECTOR:
            raise LpError("Not enough space to store all logical partition metadata slots.")
        if sup.first_logical_sector * SECTOR % g.logical_block_size != 0 or sup.size % g.logical_block_size != 0:
            raise LpError("Block device is not aligned to the logical block size.")
        names = set()
        for grp in self.groups:
            if grp.name in names:
                raise LpError("Group already exists: %s" % grp.name)
            names.add(grp.name)
        names = set()
        used = [[] for _ in self.block_devices]
        for p in self.partitions:
            if p.name in names:
                raise LpError("Attempting to create duplication partition with name: %s" % p.name)
            names.add(p.name)
            if p.group_name not in {grp.name for grp in self.groups}:
                raise LpError("Partition %s is assigned to unknown group %s" % (p.name, p.group_name))
            if p.attributes & ~ATTR_MASK:
                raise LpError("Partition %s has invalid attribute set." % p.name)
            for e in p.extents:
                if e.num_sectors <= 0:
                    raise LpError("Partition %s has an empty extent." % p.name)
                if e.target_type == TARGET_ZERO:
                    continue
                if e.target_type != TARGET_LINEAR:
                    raise LpError("Partition %s has an extent of unknown type %d." % (p.name, e.target_type))
                if e.target_source >= len(self.block_devices):
                    raise LpError("Logical partition extent has invalid block device.")
                dev = self.block_devices[e.target_source]
                if e.target_data < dev.first_logical_sector or e.end_sector > dev.size // SECTOR:
                    raise LpError("Extent table entry is out of bounds.")
                used[e.target_source].append((e.target_data, e.end_sector, p.name))
        for ivs in used:
            ivs.sort()
            for a, b in zip(ivs, ivs[1:]):
                if a[1] > b[0]:
                    raise LpError("Extents of %s and %s overlap." % (a[2], b[2]))
        for grp in self.groups:                       # liblp ValidatePartitionGroups
            if grp.maximum_size and self.group_size(grp.name) > grp.maximum_size:
                raise LpError("Partition group %s exceeds its maximum size." % grp.name)


def _check_name(name, what):
    if not isinstance(name, str) or not name:
        raise LpError("%s must have a non-empty name." % what)
    if len(name.encode("utf-8", "surrogateescape")) > NAME_LEN:
        raise LpError("%s name is too long: %s" % (what, name))
    if not _NAME_RE.match(name):
        raise LpError("%s name has invalid characters: %r" % (what, name))


def _add_extent(p, extent):
    """liblp Partition::AddExtent：与前一个 LINEAR extent 首尾相接（同一块设备）时合并。"""
    if extent.target_type == TARGET_LINEAR and p.extents and p.extents[-1].target_type == TARGET_LINEAR:
        prev = p.extents[-1]
        if prev.end_sector == extent.target_data and prev.target_source == extent.target_source:
            prev.num_sectors += extent.num_sectors
            return
    p.extents.append(extent)


# ---------------------------------------------------------------------------------------------
# 序列化
# ---------------------------------------------------------------------------------------------

def _enc_name(name, what):
    raw = name.encode("utf-8", "surrogateescape")
    if len(raw) > NAME_LEN:
        raise LpError("%s name is too long: %s" % (what, name))
    return raw            # struct 的 36s 自动补 0


def _dec_name(raw):
    return raw.split(b"\0", 1)[0].decode("utf-8", "surrogateescape")


def serialize_geometry(geometry) -> bytes:
    """liblp SerializeGeometry：52 字节结构体（校验和字段清零后算 SHA-256），补零到 4096。"""
    body = _GEOMETRY.pack(LP_METADATA_GEOMETRY_MAGIC, _GEOMETRY.size, bytes(32), geometry.metadata_max_size,
                          geometry.metadata_slot_count, geometry.logical_block_size)
    digest = hashlib.sha256(body).digest()
    body = body[:8] + digest + body[40:]
    return body + bytes(LP_METADATA_GEOMETRY_SIZE - len(body))


def _parse_geometry(block) -> Geometry:
    """liblp ParseGeometry。"""
    if len(block) < _GEOMETRY.size:
        raise LpError("Logical partition geometry is truncated.")
    magic, struct_size, checksum, max_size, slots, block_size = _GEOMETRY.unpack_from(block)
    if magic != LP_METADATA_GEOMETRY_MAGIC:
        raise LpError("Logical partition metadata has invalid geometry magic signature.")
    if struct_size > _GEOMETRY.size:
        raise LpError("Logical partition metadata has unrecognized fields.")
    tmp = bytearray(block[:struct_size])
    tmp[8:40] = bytes(32)
    if hashlib.sha256(bytes(tmp)).digest() != checksum:
        raise LpError("Logical partition metadata has invalid geometry checksum.")
    if struct_size != _GEOMETRY.size:
        raise LpError("Logical partition metadata has invalid struct size.")
    if slots == 0:
        raise LpError("Logical partition metadata has invalid slot count.")
    if max_size % SECTOR != 0:
        raise LpError("Metadata max size is not sector-aligned.")
    return Geometry(max_size, slots, block_size)


def effective_minor(md) -> int:
    """序列化时实际写出的次版本号（liblp MetadataBuilder::Export / RequireExpandedMetadataHeader）：
    用了 UPDATED/DISABLED 属性至少 10.1；头里有 flags 必须 10.2。不会比 md.minor 低。"""
    minor = md.minor
    if any(p.attributes & ATTR_MASK_V1 for p in md.partitions):
        minor = max(minor, LP_METADATA_VERSION_FOR_UPDATED_ATTR)
    if md.header_flags:
        minor = max(minor, LP_METADATA_VERSION_FOR_EXPANDED_HEADER)
    return minor


def serialize_metadata(md) -> bytes:
    """liblp SerializeMetadata：头 + 四张表（分区、extent、组、块设备，依次排列）。返回未补零的 blob。"""
    if md.major != LP_METADATA_MAJOR_VERSION:
        raise LpError("Unsupported metadata major version: %d" % md.major)
    minor = effective_minor(md)
    if minor > LP_METADATA_MINOR_VERSION_MAX:
        raise LpError("Unsupported metadata minor version: %d" % minor)
    group_index = {}
    groups = b""
    for i, g in enumerate(md.groups):
        group_index.setdefault(g.name, i)
        groups += _GROUP.pack(_enc_name(g.name, "Partition group"), g.flags, g.maximum_size)
    partitions = b""
    extents = b""
    n_extents = 0
    for p in md.partitions:
        if p.group_name not in group_index:
            raise LpError("Partition %s is assigned to unknown group %s" % (p.name, p.group_name))
        partitions += _PARTITION.pack(_enc_name(p.name, "Partition"), p.attributes, n_extents, len(p.extents),
                                      group_index[p.group_name])
        for e in p.extents:
            if e.target_type == TARGET_ZERO:
                extents += _EXTENT.pack(e.num_sectors, TARGET_ZERO, 0, 0)
            else:
                extents += _EXTENT.pack(e.num_sectors, e.target_type, e.target_data, e.target_source)
            n_extents += 1
    devices = b""
    for d in md.block_devices:
        devices += _BLOCK_DEVICE.pack(d.first_logical_sector, d.alignment, d.alignment_offset, d.size,
                                      _enc_name(d.partition_name, "Block device"), d.flags)
    tables = partitions + extents + groups + devices
    header_size = HEADER_SIZE_V1_2 if minor >= LP_METADATA_VERSION_FOR_EXPANDED_HEADER else HEADER_SIZE_V1_0
    off_e = len(partitions)
    off_g = off_e + len(extents)
    off_d = off_g + len(groups)

    def pack(header_checksum):
        h = _HEADER_V1_0.pack(
            LP_METADATA_HEADER_MAGIC, md.major, minor, header_size, header_checksum,
            len(tables), hashlib.sha256(tables).digest(),
            0, len(md.partitions), _PARTITION.size,
            off_e, n_extents, _EXTENT.size,
            off_g, len(md.groups), _GROUP.size,
            off_d, len(md.block_devices), _BLOCK_DEVICE.size)
        if header_size > HEADER_SIZE_V1_0:
            h += struct.pack("<I", md.header_flags) + bytes(header_size - HEADER_SIZE_V1_0 - 4)
        return h

    header = pack(hashlib.sha256(pack(bytes(32))).digest())
    return header + tables


def _valid_blob(md) -> bytes:
    """liblp ValidateAndSerializeMetadata：检查后序列化，并确认放得进一个槽。"""
    md.validate()
    blob = serialize_metadata(md)
    if len(blob) > md.geometry.metadata_max_size:
        raise LpError("Logical partition metadata is too large. %d > %d" % (len(blob), md.geometry.metadata_max_size))
    return blob


def _parse_header(buf, where=""):
    """liblp ReadMetadataHeader。buf 至少要有头那么长；返回 (字段元组, header_size, flags)。"""
    if len(buf) < HEADER_SIZE_V1_0:
        raise LpError("Logical partition metadata header is truncated.")
    f = _HEADER_V1_0.unpack_from(buf)
    magic, major, minor, header_size, header_checksum = f[0:5]
    if magic != LP_METADATA_HEADER_MAGIC:
        raise LpError("Logical partition metadata has invalid magic value.")
    if major != LP_METADATA_MAJOR_VERSION or minor > LP_METADATA_MINOR_VERSION_MAX:
        raise LpError("Logical partition metadata has incompatible version.")
    expected = HEADER_SIZE_V1_2 if minor >= LP_METADATA_VERSION_FOR_EXPANDED_HEADER else HEADER_SIZE_V1_0
    if header_size != expected:
        raise LpError("Logical partition metadata has incorrect struct size.")
    if len(buf) < header_size:
        raise LpError("Logical partition metadata header is truncated.")
    tmp = bytearray(buf[:header_size])
    tmp[12:44] = bytes(32)
    if hashlib.sha256(bytes(tmp)).digest() != header_checksum:
        raise LpError("Logical partition metadata has invalid checksum.")
    tables_size = f[5]
    sizes = (_PARTITION.size, _EXTENT.size, _GROUP.size, _BLOCK_DEVICE.size)
    for i in range(4):
        offset, num, entry = f[7 + i * 3: 10 + i * 3]
        if offset > tables_size or tables_size - offset < num * entry:   # ValidateTableBounds
            raise LpError("Logical partition metadata has invalid table bounds.")
    for i in range(4):
        if f[9 + i * 3] != sizes[i]:
            raise LpError("Logical partition metadata has invalid struct size.")
    flags = struct.unpack_from("<I", buf, HEADER_SIZE_V1_0)[0] if header_size > HEADER_SIZE_V1_0 else 0
    return f, header_size, flags


def parse_metadata_blob(geometry, buf) -> Metadata:
    """liblp ParseMetadata：buf 是从某个槽起点读出的字节（至多 metadata_max_size）。任何一项不过都抛 LpError。"""
    f, header_size, flags = _parse_header(buf)
    minor = f[2]
    tables_size, tables_checksum = f[5], f[6]
    if tables_size > geometry.metadata_max_size:
        raise LpError("Invalid partition metadata header table size.")
    tables = bytes(buf[header_size:header_size + tables_size])
    if len(tables) != tables_size:
        raise LpError("Logical partition metadata tables are truncated.")
    if hashlib.sha256(tables).digest() != tables_checksum:
        raise LpError("Logical partition metadata has invalid table checksum.")
    (p_off, p_num, p_sz), (e_off, e_num, e_sz), (g_off, g_num, g_sz), (d_off, d_num, d_sz) = \
        [f[7 + i * 3: 10 + i * 3] for i in range(4)]
    valid_attributes = ATTR_MASK if minor >= LP_METADATA_VERSION_FOR_UPDATED_ATTR else ATTR_MASK_V0

    raw_partitions = []
    for i in range(p_num):
        name, attributes, first, num, group_index = _PARTITION.unpack_from(tables, p_off + i * p_sz)
        if attributes & ~valid_attributes:
            raise LpError("Logical partition has invalid attribute set.")
        if first + num > 0xFFFFFFFF:
            raise LpError("Logical partition first_extent_index + num_extents overflowed.")
        if first + num > e_num:
            raise LpError("Logical partition has invalid extent list.")
        if group_index >= g_num:
            raise LpError("Logical partition has invalid group index.")
        raw_partitions.append((_dec_name(name), attributes, first, num, group_index))
    extents = []
    for i in range(e_num):
        num_sectors, target_type, target_data, target_source = _EXTENT.unpack_from(tables, e_off + i * e_sz)
        if target_type == TARGET_LINEAR and target_source >= d_num:
            raise LpError("Logical partition extent has invalid block device.")
        extents.append(Extent(num_sectors, target_type, target_data, target_source))
    groups = []
    for i in range(g_num):
        name, gflags, maximum_size = _GROUP.unpack_from(tables, g_off + i * g_sz)
        groups.append(Group(_dec_name(name), gflags, maximum_size))
    devices = []
    for i in range(d_num):
        first, alignment, alignment_offset, size, name, dflags = _BLOCK_DEVICE.unpack_from(tables, d_off + i * d_sz)
        devices.append(BlockDevice(first, alignment, alignment_offset, size, _dec_name(name), dflags))
    if not devices:
        raise LpError("Metadata does not specify a super device.")
    region = total_metadata_size(geometry.metadata_max_size, geometry.metadata_slot_count)
    if region > devices[0].first_logical_sector * SECTOR:
        raise LpError("Logical partition metadata overlaps with logical partition contents.")
    partitions = [Partition(name, attributes, groups[gi].name, [_copy.copy(e) for e in extents[first:first + num]])
                  for name, attributes, first, num, gi in raw_partitions]
    return Metadata(Geometry(geometry.metadata_max_size, geometry.metadata_slot_count, geometry.logical_block_size),
                    f[1], minor, flags, partitions, groups, devices)


# ---------------------------------------------------------------------------------------------
# 文件读写
# ---------------------------------------------------------------------------------------------

@contextlib.contextmanager
def _opened(target, mode):
    """target 可以是路径或已打开的二进制文件对象（文件对象不会被关闭）。"""
    if isinstance(target, (str, bytes, os.PathLike)):
        f = open(target, mode)
        try:
            yield f
        finally:
            f.close()
    else:
        yield target


def _pread(f, offset, length):
    f.seek(offset)
    return f.read(length)


def read_geometry(f) -> Geometry:
    """liblp ReadGeometry：先读主几何区（偏移 4096），校验不过再读备份（8192）；都不行抛 LpError。
    f 是路径或文件对象。"""
    with _opened(f, "rb") as fh:
        return _read_geometry(fh)[0]


def _read_geometry(fh):
    try:
        return _parse_geometry(_pread(fh, LP_PARTITION_RESERVED_BYTES, LP_METADATA_GEOMETRY_SIZE)), "primary"
    except LpError as primary_err:
        try:
            g = _parse_geometry(_pread(fh, LP_PARTITION_RESERVED_BYTES + LP_METADATA_GEOMETRY_SIZE,
                                       LP_METADATA_GEOMETRY_SIZE))
        except LpError as backup_err:
            raise LpError("主、备几何区都无效：%s / %s" % (primary_err, backup_err))
        return g, "backup"


def read_metadata(path_or_fileobj, slot=0) -> Metadata:
    """liblp ReadMetadata：读指定槽，先主副本，校验不过再用备份；都不行抛 LpError。
    返回值的 source 是 "primary" 或 "backup"，warnings 里有回退的原因。"""
    with _opened(path_or_fileobj, "rb") as fh:
        geometry, geo_src = _read_geometry(fh)
        if not isinstance(slot, int) or slot < 0 or slot >= geometry.metadata_slot_count:
            raise LpError("Invalid metadata slot number: %s (slot count %d)" % (slot, geometry.metadata_slot_count))
        warnings = []
        if geo_src == "backup":
            warnings.append("主几何区校验失败，改用备份")
        try:
            md = parse_metadata_blob(geometry, _pread(fh, primary_metadata_offset(geometry, slot),
                                                      geometry.metadata_max_size))
            md.source = "primary"
        except LpError as primary_err:
            try:
                md = parse_metadata_blob(geometry, _pread(fh, backup_metadata_offset(geometry, slot),
                                                          geometry.metadata_max_size))
            except LpError as backup_err:
                raise LpError("槽 %d 的主、备元数据都无效：%s / %s" % (slot, primary_err, backup_err))
            md.source = "backup"
            warnings.append("槽 %d 的主元数据校验失败（%s），改用备份" % (slot, primary_err))
        md.warnings = warnings
        return md


def _slot_list(geometry, slots):
    if slots is None:
        return list(range(geometry.metadata_slot_count))
    if isinstance(slots, int):
        slots = [slots]
    out = []
    for s in slots:
        if not isinstance(s, int) or s < 0 or s >= geometry.metadata_slot_count:
            raise LpError("Invalid metadata slot number: %s (slot count %d)" % (s, geometry.metadata_slot_count))
        out.append(s)
    return out


def write_metadata(path_or_fileobj, md, slots=None, write_geometry=False) -> None:
    """把 md 写进已有的 super：每个指定槽的主副本和备份都写（slots=None 写全部槽，fastbootd 也是全部槽）。
    序列化结果必须放得进 metadata_max_size；每个槽补零写满。
    默认不动几何区，并要求文件里现有的几何区与 md.geometry 相同（liblp：几何区一经写入不再改变）；
    write_geometry=True 用于新建镜像，同时写两份几何区。"""
    blob = _valid_blob(md)
    g = md.geometry
    which = _slot_list(g, slots)
    padded = blob + bytes(g.metadata_max_size - len(blob))
    with _opened(path_or_fileobj, "r+b") as fh:
        if write_geometry:
            geo = serialize_geometry(g)
            fh.seek(LP_PARTITION_RESERVED_BYTES)
            fh.write(geo + geo)
        else:
            on_disk = _read_geometry(fh)[0]
            if on_disk != g:
                raise LpError("Incompatible geometry: on-disk %r, metadata %r" % (on_disk, g))
        for s in which:
            fh.seek(primary_metadata_offset(g, s))
            fh.write(padded)
        for s in which:
            fh.seek(backup_metadata_offset(g, s))
            fh.write(padded)
        fh.flush()


def new_metadata(device_size, metadata_max_size=65536, metadata_slots=3, logical_block_size=4096,
                 alignment=DEFAULT_ALIGNMENT, virtual_ab=True, groups=(), super_name=DEFAULT_SUPER_NAME,
                 alignment_offset=0) -> Metadata:
    """空的分区表，参数检查和 first_logical_sector 的算法同 liblp MetadataBuilder::Init（lpmake 的默认值）。
    groups：[(名字, 最大字节数)] 或 [(名字, 最大字节数, flags)]；"default" 组总是第 0 个。
    virtual_ab=True → 头里带 VIRTUAL_AB_DEVICE，版本 10.2（256 字节头）；否则 10.0。"""
    if metadata_max_size < HEADER_SIZE_V1_2:
        raise LpError("Invalid metadata max size.")
    if metadata_slots <= 0:
        raise LpError("Invalid metadata slot count.")
    if metadata_max_size > 0xFFFFFFFF:
        raise LpError("Metadata max size is too large.")
    metadata_max_size = _align_to(metadata_max_size, SECTOR)
    if not device_size:
        raise LpError("Device size cannot be zero.")
    if not logical_block_size or logical_block_size % SECTOR != 0:
        raise LpError("Logical block size must be a multiple of %d." % SECTOR)
    if device_size % logical_block_size != 0:
        raise LpError("Block device %s size %d is not a multiple of its block size %d."
                      % (super_name, device_size, logical_block_size))
    if alignment % SECTOR != 0:
        raise LpError("Alignment for partition %s is not sector-aligned." % super_name)
    if alignment_offset % SECTOR != 0:
        raise LpError("Alignment offset for partition %s is not sector-aligned." % super_name)
    _enc_name(super_name, "Block device")
    total_reserved = total_metadata_size(metadata_max_size, metadata_slots)
    if device_size < total_reserved:
        raise LpError("Attempting to create metadata on a block device that is too small.")
    if alignment:                                     # alignment_offset 只存进表里，不参与计算（同 liblp）
        free_area_start = _align_to(total_reserved, alignment)
    else:
        free_area_start = _align_to(total_reserved, logical_block_size)
    if free_area_start % SECTOR != 0:
        free_area_start = _align_to(free_area_start, SECTOR)
    first_sector = free_area_start // SECTOR
    if device_size < first_sector * SECTOR + logical_block_size:
        raise LpError("Device must be at least %d bytes, only has %d."
                      % (first_sector * SECTOR + logical_block_size, device_size))
    md = Metadata(Geometry(metadata_max_size, metadata_slots, logical_block_size))
    md.block_devices.append(BlockDevice(first_sector, alignment, alignment_offset, device_size, super_name, 0))
    md.groups.append(Group(DEFAULT_GROUP, 0, 0))
    for entry in groups:
        name, maximum_size = entry[0], entry[1]
        flags = entry[2] if len(entry) > 2 else 0
        if name == DEFAULT_GROUP:
            continue
        md.add_group(name, maximum_size, flags)
    if virtual_ab:
        md.minor = LP_METADATA_VERSION_FOR_EXPANDED_HEADER
        md.header_flags |= HEADER_FLAG_VIRTUAL_AB_DEVICE
    return md


def _is_zero(chunk):
    return chunk == _ZERO_CHUNK[:len(chunk)] if len(chunk) <= _CHUNK else not any(chunk)


def _next_data(f, pos, end):
    """pos 之后第一个有数据的位置（用 SEEK_DATA 跳过空洞），不超过 end；不支持时返回 pos。
    直接对 fd 做 lseek 后把位置放回去，不打乱文件对象自己记的偏移。"""
    seek_data = getattr(os, "SEEK_DATA", None)
    if seek_data is None or pos >= end:
        return pos
    try:
        if f.writable():
            f.flush()
        fd = f.fileno()
        saved = os.lseek(fd, 0, os.SEEK_CUR)
    except (OSError, AttributeError, ValueError):
        return pos
    try:
        if pos >= os.fstat(fd).st_size:
            return end
        return min(max(os.lseek(fd, pos, seek_data), pos), end)
    except OSError as e:
        return end if e.errno == errno.ENXIO else pos     # ENXIO：pos 之后全是空洞
    finally:
        os.lseek(fd, saved, os.SEEK_SET)


def _copy_range(src, src_off, dst, dst_off, length, sparse=True, dst_is_fresh=False):
    """把 src[src_off:+length] 写到 dst[dst_off:+length]，按 1 MiB 一块。
    sparse：全零的块不写（保持稀疏）；目标不是新文件时，目标上原来非零的块会被写成零，保证结果正确。"""
    done = 0
    while done < length:
        if sparse:
            nxt = _next_data(src, src_off + done, src_off + length) - src_off
            if not dst_is_fresh:
                nxt = min(nxt, _next_data(dst, dst_off + done, dst_off + length) - dst_off)
            if nxt >= length:
                break
            if nxt - done >= _CHUNK:
                done += ((nxt - done) // _CHUNK) * _CHUNK
        n = min(_CHUNK, length - done)
        src.seek(src_off + done)
        chunk = src.read(n)
        if len(chunk) < n:                          # 源比预期短：当作零
            chunk += bytes(n - len(chunk))
        if sparse and _is_zero(chunk):
            if not dst_is_fresh:
                dst.seek(dst_off + done)
                old = dst.read(n)
                if old and not _is_zero(old):
                    dst.seek(dst_off + done)
                    dst.write(bytes(len(old)))
        else:
            dst.seek(dst_off + done)
            dst.write(chunk)
        done += n


def _write_partition_data(fh, md, name, in_path, sparse=True, fresh=False):
    ranges = md.byte_ranges(name)
    size = os.path.getsize(in_path)
    if size > md.partition_size(name):
        raise LpError("Image for partition %s is too large (%d > %d)." % (name, size, md.partition_size(name)))
    with open(in_path, "rb") as src:
        pos = 0
        for off, length in ranges:
            if pos >= size:
                break
            n = min(length, size - pos)
            _copy_range(src, pos, fh, off, n, sparse=sparse, dst_is_fresh=fresh)
            pos += n


def write_image(path, md, images=None, sparse=True) -> None:
    """新建 super 镜像文件：长度 = 块设备大小（稀疏），写几何区和全部槽的主备元数据，
    再把 images（分区名 → 文件路径，None 表示不写内容）按 extent 拷进去。
    sparse=True 时全零的 1 MiB 块不写。镜像比分区大抛 LpError。"""
    images = images or {}
    _valid_blob(md)
    if len(md.block_devices) != 1:
        raise LpError("write_image only supports a single super block device.")
    for name, src in images.items():
        if md.find(name) is None:
            raise LpError("Could not find partition: %s" % name)
        if src is not None and os.path.getsize(src) > md.partition_size(name):
            raise LpError("Image for partition %s is too large (%d > %d)."
                          % (name, os.path.getsize(src), md.partition_size(name)))
    with open(path, "wb") as fh:
        pass
    os.truncate(path, md.device_size)
    with open(path, "r+b") as fh:
        write_metadata(fh, md, None, write_geometry=True)
        for name, src in images.items():
            if src is not None:
                _write_partition_data(fh, md, name, src, sparse=sparse, fresh=True)


def create_super(path, device_size=None, md=None, images=None, sparse=True, **params) -> Metadata:
    """新建 super 镜像的便捷入口。给 md 就直接写；否则用 new_metadata(device_size, **params) 建一个空表。
    params 里可以带 partitions=[(名字, 字节数[, 组[, 属性]])]，按顺序 add_partition。返回写入的 Metadata。"""
    partitions = params.pop("partitions", ())
    if md is None:
        if device_size is None:
            raise LpError("create_super needs device_size or md.")
        md = new_metadata(device_size, **params)
    elif params:
        raise LpError("create_super: md and new_metadata parameters are mutually exclusive.")
    elif device_size is not None and device_size != md.device_size:
        raise LpError("create_super: device_size %d does not match metadata (%d)." % (device_size, md.device_size))
    for entry in partitions:
        md.add_partition(entry[0], entry[1], entry[2] if len(entry) > 2 else DEFAULT_GROUP,
                         entry[3] if len(entry) > 3 else 0)
    write_image(path, md, images, sparse=sparse)
    return md


def read_partition(path, md, name, out_path) -> int:
    """把分区内容读到 out_path（稀疏：全零的块不写，ZERO extent 留空洞）。返回分区字节数。"""
    p = md._get(name)
    with _opened(path, "rb") as fh, open(out_path, "wb") as out:
        pos = 0
        for e in p.extents:
            length = e.num_sectors * SECTOR
            if e.target_type == TARGET_LINEAR:
                if e.target_source != 0:
                    raise LpError("Partition %s has an extent outside the super device." % name)
                _copy_range(fh, e.target_data * SECTOR, out, pos, length, sparse=True, dst_is_fresh=True)
            elif e.target_type != TARGET_ZERO:
                raise LpError("Partition %s has an extent of unknown type %d." % (name, e.target_type))
            pos += length
        out.flush()
        os.truncate(out.fileno(), pos)
    return pos


def write_partition(path, md, name, in_path) -> int:
    """把 in_path 写进分区（从分区开头起；和 fastboot flash 一样，镜像比分区小时后面的内容不动）。
    稀疏：源里全零的块只在目标原来非零时才写。镜像比分区大抛 LpError。返回写入的字节数。"""
    with _opened(path, "r+b") as fh:
        _write_partition_data(fh, md, name, in_path, sparse=True, fresh=False)
        fh.flush()
    return os.path.getsize(in_path)


def zero_ranges(path, ranges) -> None:
    """把 super 里的若干字节区间 [(偏移, 长度)] 清零：只改写原来非零的 1 MiB 块，空洞保持空洞。
    （模拟设备删除分区后想让文件内容回到“没写过”的样子时用。）"""
    with _opened(path, "r+b") as fh:
        for off, length in ranges:
            done = 0
            while done < length:
                nxt = _next_data(fh, off + done, off + length) - off
                if nxt >= length:
                    break
                if nxt - done >= _CHUNK:
                    done += ((nxt - done) // _CHUNK) * _CHUNK
                n = min(_CHUNK, length - done)
                fh.seek(off + done)
                old = fh.read(n)
                if old and not _is_zero(old):
                    fh.seek(off + done)
                    fh.write(bytes(len(old)))
                done += n
        fh.flush()


def metadata_slot_digests(path) -> List[str]:
    """每个元数据槽主副本的 SHA-256（十六进制）。头能解析时只算有效字节（header_size + tables_size，
    和 serialize_metadata 的结果相同）；头坏了就算整个槽（metadata_max_size 字节）。"""
    out = []
    with _opened(path, "rb") as fh:
        geometry = _read_geometry(fh)[0]
        for slot in range(geometry.metadata_slot_count):
            buf = _pread(fh, primary_metadata_offset(geometry, slot), geometry.metadata_max_size)
            n = len(buf)
            try:
                f, header_size, _flags = _parse_header(buf)
                if header_size + f[5] <= len(buf):
                    n = header_size + f[5]
            except LpError:
                pass
            out.append(hashlib.sha256(buf[:n]).hexdigest())
    return out


# ---------------------------------------------------------------------------------------------
# 调试输出：python3 -m psl.lp dump <super.img> [--slot N] [--json]
# ---------------------------------------------------------------------------------------------

def _flag_string(value, names, none="none"):
    parts = [n for bit, n in names if value & bit]
    return ",".join(parts) if parts else none


_ATTR_NAMES = ((ATTR_READONLY, "readonly"), (ATTR_SLOT_SUFFIXED, "slot-suffixed"),
               (ATTR_UPDATED, "updated"), (ATTR_DISABLED, "disabled"))
_HEADER_FLAG_NAMES = ((HEADER_FLAG_VIRTUAL_AB_DEVICE, "virtual_ab_device"),
                      (HEADER_FLAG_OVERLAYS_ACTIVE, "overlays_active"))


def dump_text(md, slot=0) -> str:
    """和 AOSP lpdump 的文本输出相同的格式（provision/tests/lp-crosscheck.sh 逐行对比两者）。"""
    blob = serialize_metadata(md)
    minor = effective_minor(md)
    sep = "------------------------"
    out = ["Slot %d:" % slot,
           "Metadata version: %d.%d" % (md.major, minor),
           "Metadata size: %d bytes" % len(blob),
           "Metadata max size: %d bytes" % md.geometry.metadata_max_size,
           "Metadata slot count: %d" % md.geometry.metadata_slot_count,
           "Header flags: %s" % _flag_string(md.header_flags, _HEADER_FLAG_NAMES),
           "Partition table:", sep]
    layout = []
    for p in md.partitions:
        out += ["  Name: %s" % p.name, "  Group: %s" % p.group_name,
                "  Attributes: %s" % _flag_string(p.attributes, _ATTR_NAMES), "  Extents:"]
        first = 0
        for e in p.extents:
            line = "    %d .. %d " % (first, first + e.num_sectors - 1)
            first += e.num_sectors
            if e.target_type == TARGET_LINEAR:
                dev = md.block_devices[e.target_source]
                line += "linear %s %d" % (dev.partition_name, e.target_data)
                layout.append((e.target_source, e.target_data, e.end_sector, dev.partition_name, p.name, e.num_sectors))
            elif e.target_type == TARGET_ZERO:
                line += "zero"
            out.append(line)
        out.append(sep)
    out += ["Super partition layout:", sep]
    for _src, start, end, dev_name, name, n in sorted(layout):
        out.append("%s: %d .. %d: %s (%d sectors)" % (dev_name, start, end, name, n))
    out += [sep, "Block device table:", sep]
    for d in md.block_devices:
        out += ["  Partition name: %s" % d.partition_name, "  First sector: %d" % d.first_logical_sector,
                "  Size: %d bytes" % d.size,
                "  Flags: %s" % _flag_string(d.flags, ((BLOCK_DEVICE_SLOT_SUFFIXED, "slot-suffixed"),)), sep]
    out += ["Group table:", sep]
    for g in md.groups:
        out += ["  Name: %s" % g.name, "  Maximum size: %d bytes" % g.maximum_size,
                "  Flags: %s" % _flag_string(g.flags, ((GROUP_SLOT_SUFFIXED, "slot-suffixed"),)), sep]
    return "\n".join(out) + "\n"


def dump_dict(md, slot=0) -> dict:
    """JSON 友好的完整描述。"""
    return {
        "slot": slot,
        "source": md.source,
        "warnings": list(md.warnings),
        "version": "%d.%d" % (md.major, effective_minor(md)),
        "header_flags": md.header_flags,
        "metadata_size": len(serialize_metadata(md)),
        "geometry": {"metadata_max_size": md.geometry.metadata_max_size,
                     "metadata_slot_count": md.geometry.metadata_slot_count,
                     "logical_block_size": md.geometry.logical_block_size},
        "partitions": [{"name": p.name, "attributes": p.attributes, "group": p.group_name, "size": p.size,
                        "extents": [{"num_sectors": e.num_sectors, "target_type": e.target_type,
                                     "target_data": e.target_data, "target_source": e.target_source}
                                    for e in p.extents]} for p in md.partitions],
        "groups": [{"name": g.name, "flags": g.flags, "maximum_size": g.maximum_size} for g in md.groups],
        "block_devices": [{"partition_name": d.partition_name, "first_logical_sector": d.first_logical_sector,
                           "alignment": d.alignment, "alignment_offset": d.alignment_offset, "size": d.size,
                           "flags": d.flags} for d in md.block_devices],
        "free_regions": [[s, n] for s, n in md.free_regions()],
        "free_bytes": md.free_bytes(),
    }


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m psl.lp", description="super（liblp）元数据调试工具，只读。")
    sub = ap.add_subparsers(dest="cmd")
    d = sub.add_parser("dump", help="打印某个槽的元数据（文本格式同 lpdump）")
    d.add_argument("image")
    d.add_argument("--slot", type=int, default=0)
    d.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd != "dump":
        ap.print_usage(sys.stderr)
        return 2
    try:
        md = read_metadata(args.image, args.slot)
    except (LpError, OSError) as e:
        print("错误: %s" % e, file=sys.stderr)
        return 1
    for w in md.warnings:
        print("警告: %s" % w, file=sys.stderr)
    if args.json:
        json.dump(dump_dict(md, args.slot), sys.stdout, indent=1, ensure_ascii=False, sort_keys=True)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(dump_text(md, args.slot))
    return 0


if __name__ == "__main__":
    sys.exit(main())
