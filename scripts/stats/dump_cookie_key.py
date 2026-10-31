#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dump_cookie_key.py —— 从 Edge 自动化 profile 的 Local State 解出 cookie AES 密钥

配合 scripts/stats/fetch_stats_cookie.mjs（浏览器起不来时的降级取数通道）。
只读 Local State；密钥用当前用户的 DPAPI 解封，写到 %TEMP%\bili_aes_key.b64。
不打印密钥内容，不写回浏览器 profile。

用法：
    python scripts/stats/dump_cookie_key.py
    python scripts/stats/dump_cookie_key.py --out D:\tmp\key.b64
"""
import argparse
import base64
import ctypes
import ctypes.wintypes as wt
import json
import os


class Blob(ctypes.Structure):
    _fields_ = [('cbData', wt.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]


def unprotect(data: bytes) -> bytes:
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = Blob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise OSError('CryptUnprotectData 失败: %d' % ctypes.GetLastError())
    return ctypes.string_at(blob_out.pbData, blob_out.cbData)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--profile', default=os.path.join(os.environ['LOCALAPPDATA'], 'bili-automation-profile'))
    ap.add_argument('--out', default=os.path.join(os.environ.get('TEMP', '.'), 'bili_aes_key.b64'))
    args = ap.parse_args()

    state_path = os.path.join(args.profile, 'Local State')
    with open(state_path, encoding='utf-8') as f:
        state = json.load(f)
    raw = base64.b64decode(state['os_crypt']['encrypted_key'])
    if raw[:5] != b'DPAPI':
        raise SystemExit('encrypted_key 不是 DPAPI 格式（%r）' % raw[:5])
    key = unprotect(raw[5:])
    if len(key) != 32:
        raise SystemExit('解出的密钥长度异常: %d' % len(key))
    with open(args.out, 'w', encoding='ascii') as f:
        f.write(base64.b64encode(key).decode())
    print('✓ 密钥已写入 %s（%d 字节）' % (args.out, len(key)))


if __name__ == '__main__':
    main()
