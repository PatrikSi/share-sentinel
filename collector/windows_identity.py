"""Local Windows process-token evidence. No remote SMB/AD identity assertion."""

import ctypes
import os
import struct
import sys
import uuid
from pathlib import Path

import identity_contract as contract
from identity_snapshot import SnapshotBuilder

MAX_TOKEN_BYTES = 1048576
MAX_TOKEN_GROUPS = 4096


def sid_from_buffer(pointer, buffer_start, buffer_size):
    if not isinstance(pointer, int) or pointer < buffer_start or pointer + 8 > buffer_start + buffer_size:
        raise ValueError("native_token_sid_pointer_invalid")
    header = ctypes.string_at(pointer, 8)
    count = header[1]
    if header[0] != 1 or count > 15 or pointer + 8 + count * 4 > buffer_start + buffer_size:
        raise ValueError("native_token_sid_bounds_invalid")
    raw = ctypes.string_at(pointer, 8 + count * 4)
    authority = int.from_bytes(raw[2:8], "big")
    values = struct.unpack_from("<" + "I" * count, raw, 8)
    return contract.sid("S-1-" + str(authority) + "".join("-" + str(value) for value in values))


def _token_has_restrictions(get_token_information, token):
    from ctypes import wintypes

    # TokenHasRestrictions (21) can return a one-byte BOOLEAN despite the
    # documented DWORD. Supply DWORD-aligned storage and read only valid bytes.
    flag = ctypes.c_uint32()
    returned = wintypes.DWORD()
    if not get_token_information(token, 21, ctypes.byref(flag), ctypes.sizeof(flag), ctypes.byref(returned)):
        raise ValueError("native_token_query_failed")
    if returned.value == 1:
        return bool(ctypes.c_ubyte.from_buffer(flag).value)
    if returned.value == ctypes.sizeof(flag):
        return bool(flag.value)
    raise ValueError("native_token_restriction_buffer_invalid")


def read_process_token():
    if sys.platform != "win32":
        raise ValueError("windows_native_token_requires_windows")
    import winreg
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.OpenProcessToken.restype = wintypes.BOOL
    security.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    security.GetTokenInformation.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    class SidAndAttributes(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD)]

    token = wintypes.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise ValueError("native_process_token_query_denied")
    try:

        def query(kind):
            required = wintypes.DWORD()
            security.GetTokenInformation(token, kind, None, 0, ctypes.byref(required))
            if not 0 < required.value <= MAX_TOKEN_BYTES:
                raise ValueError("native_token_buffer_limit")
            buffer = ctypes.create_string_buffer(required.value)
            if not security.GetTokenInformation(
                token, kind, buffer, len(buffer), ctypes.byref(required)
            ) or required.value > len(buffer):
                raise ValueError("native_token_query_failed")
            return buffer

        user_buffer = query(1)
        user = SidAndAttributes.from_buffer(user_buffer)
        user_sid = sid_from_buffer(user.sid, ctypes.addressof(user_buffer), len(user_buffer))
        groups_buffer = query(2)
        count = wintypes.DWORD.from_buffer(groups_buffer).value
        if count > MAX_TOKEN_GROUPS:
            raise ValueError("native_token_group_limit")
        alignment = ctypes.alignment(SidAndAttributes)
        offset = (ctypes.sizeof(wintypes.DWORD) + alignment - 1) // alignment * alignment
        if offset + count * ctypes.sizeof(SidAndAttributes) > len(groups_buffer):
            raise ValueError("native_token_group_buffer_invalid")
        groups = []
        for index in range(count):
            item = SidAndAttributes.from_buffer(groups_buffer, offset + index * ctypes.sizeof(SidAndAttributes))
            groups.append(
                (sid_from_buffer(item.sid, ctypes.addressof(groups_buffer), len(groups_buffer)), item.attributes)
            )
        has_been_filtered = _token_has_restrictions(security.GetTokenInformation, token)
    finally:
        kernel.CloseHandle(token)
    with winreg.OpenKey(
        winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY
    ) as key:
        machine = str(uuid.UUID(str(winreg.QueryValueEx(key, "MachineGuid")[0])))
    return {"user_sid": user_sid, "groups": groups, "machine_guid": machine, "has_been_filtered": has_been_filtered}


def token_snapshot(*, collector_version, expiry_hours=24, read_token=None):
    evidence = (read_token or read_process_token)()
    if len(evidence["groups"]) > MAX_TOKEN_GROUPS:
        raise ValueError("native_token_group_limit")
    builder = SnapshotBuilder(
        run_id=str(uuid.uuid4()),
        provider="windows_sid",
        issuer={"namespace": "windows_machine_guid", "id": evidence["machine_guid"]},
        roots=[{"native_id": evidence["user_sid"]}],
        scope_kind="windows_token",
        expiry_hours=expiry_hours,
        provenance={
            "method": "windows_process_token_v1",
            "collector": "share-sentinel-identity-export",
            "collector_version": collector_version,
            "consistency": "token_observation",
            "has_been_filtered": evidence["has_been_filtered"],
            "machine_identity_source": "windows_registry_machine_guid",
            "group_attributes_projection": "enabled_and_deny_only",
        },
    )
    user_key = builder.add_node(
        {"native_id": evidence["user_sid"]}, "user", attributes={"enabled": True, "deny_only": False}
    )
    for native, flags in evidence["groups"]:
        if type(flags) is not int or not 0 <= flags <= 4294967295:
            raise ValueError("native_token_group_attributes_invalid")
        attributes = {"enabled": bool(flags & 0x4), "deny_only": bool(flags & 0x10)}
        key = builder.add_node({"native_id": native}, "group", attributes=attributes)
        builder.add_edge(key, user_key, attributes=attributes)
    bundle = builder.finish(
        retrieval_state="complete",
        semantic_completeness="partial",
        limitations=[
            "local_process_token_is_not_remote_smb_token",
            "flat_token_membership_not_directory_nesting",
            "privileges_restricted_token_and_share_acl_not_evaluated",
            "machine_guid_uniqueness_not_verified",
        ],
    )
    return bundle, evidence["user_sid"]


def private_windows_open(path, user_sid):
    """CREATE_NEW with owner/SYSTEM DACL at creation, before any file data."""
    if sys.platform != "win32":
        raise ValueError("windows_private_acl_requires_windows")
    import msvcrt
    from ctypes import wintypes

    security = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetVolumePathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    kernel.GetVolumePathNameW.restype = wintypes.BOOL
    volume_root = ctypes.create_unicode_buffer(32768)
    if not kernel.GetVolumePathNameW(str(Path(path).parent), volume_root, len(volume_root)):
        raise ValueError("windows_export_volume_unavailable")
    kernel.GetDriveTypeW.argtypes = [wintypes.LPCWSTR]
    kernel.GetDriveTypeW.restype = wintypes.UINT
    if kernel.GetDriveTypeW(volume_root.value) not in {2, 3, 6}:
        raise ValueError("windows_export_requires_local_writable_drive")
    kernel.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    kernel.GetVolumeInformationW.restype = wintypes.BOOL
    flags = wintypes.DWORD()
    if (
        not kernel.GetVolumeInformationW(volume_root.value, None, 0, None, None, ctypes.byref(flags), None, 0)
        or not flags.value & 0x8
    ):
        raise ValueError("windows_export_requires_persistent_acls")
    kernel.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    kernel.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    kernel.GetVolumeInformationByHandleW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPWSTR,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    kernel.GetVolumeInformationByHandleW.restype = wintypes.BOOL
    kernel.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.SetFileInformationByHandle.restype = wintypes.BOOL
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.DWORD),
    ]
    security.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", wintypes.BOOL)]

    class FileDispositionInfo(ctypes.Structure):
        _fields_ = [("delete_file", wintypes.BYTE)]  # FILE_DISPOSITION_INFO uses BOOLEAN, not BOOL.

    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(SecurityAttributes),
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    native = contract.sid(user_sid)
    descriptor_pointer = ctypes.c_void_p()
    if not security.ConvertStringSecurityDescriptorToSecurityDescriptorW(
        f"D:P(A;;FA;;;SY)(A;;FA;;;{native})", 1, ctypes.byref(descriptor_pointer), None
    ):
        raise ValueError("windows_private_acl_conversion_failed")
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor_pointer, False)
        # Retain private creation rights, and request attributes/DELETE for
        # actual-handle validation and cleanup of a rejected empty target.
        handle = kernel.CreateFileW(str(path), 0x40070080, 0, ctypes.byref(attributes), 1, 0x80, None)
        if handle in {None, ctypes.c_void_p(-1).value}:
            if ctypes.get_last_error() in {80, 183}:
                raise FileExistsError("windows_export_target_exists")
            raise ValueError("windows_private_export_create_failed")
        try:
            final_path = ctypes.create_unicode_buffer(32768)
            length = kernel.GetFinalPathNameByHandleW(handle, final_path, len(final_path), 1)  # VOLUME_NAME_GUID.
            prefix = "\\\\?\\Volume{"
            guid_end = len(prefix) + 36
            if (
                not 0 < length < len(final_path)
                or not final_path.value.startswith(prefix)
                or final_path.value[guid_end : guid_end + 2] != "}\\"
                or len(final_path.value) <= guid_end + 2
            ):
                raise ValueError("windows_export_opened_target_not_local_volume")
            contract.identifier(final_path.value[len(prefix) : guid_end])
            actual_root = final_path.value[: guid_end + 2]
            if kernel.GetDriveTypeW(actual_root) not in {2, 3, 6}:
                raise ValueError("windows_export_opened_target_not_local_volume")
            actual_flags = wintypes.DWORD()
            if (
                not kernel.GetVolumeInformationByHandleW(
                    handle, None, 0, None, None, ctypes.byref(actual_flags), None, 0
                )
                or not actual_flags.value & 0x8
            ):
                raise ValueError("windows_export_opened_target_requires_persistent_acls")
            return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except BaseException as original:
            # The path may now resolve elsewhere. Delete only the newly
            # created, still-empty file through its existing exclusive handle.
            disposition = FileDispositionInfo(True)
            marked = closed = False
            try:
                marked = bool(
                    kernel.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), ctypes.sizeof(disposition))
                )
            except Exception:
                pass
            try:
                closed = bool(kernel.CloseHandle(handle))
            except Exception:
                pass
            if not marked or not closed:
                raise ValueError("windows_export_empty_target_cleanup_incomplete") from original
            raise
    finally:
        kernel.LocalFree(descriptor_pointer)
