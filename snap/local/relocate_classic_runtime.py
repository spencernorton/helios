#!/usr/bin/env python3
"""Prime-time runtime relocation for Helios's classic core26 Snap.

Classic snaps cannot use Snapcraft ``layout:`` bind mounts, yet Ubuntu 26.04's
WebKitGTK 6.0, Glycin image loaders, gdk-pixbuf loaders and Fontconfig bake
``/usr/...`` paths into binaries and configuration files:

1. ``libwebkitgtk-6.0.so.4`` embeds NUL-terminated ``/usr/lib/<arch>/webkitgtk-6.0``
   and ``/usr/lib/<arch>/webkitgtk-6.0/injected-bundle/`` paths without a
   ``WEBKIT_EXEC_PATH`` override. We create an exact-byte-length relative
   symlink inside ``$PRIME/lib/`` pointing to ``../usr/lib/<arch>/webkitgtk-6.0``
   and patch both compiled-in strings in place (same size, count == 1 each).
2. ``usr/share/glycin-loaders/**/conf.d/*.conf`` points ``Exec=`` at
   ``/usr/libexec/glycin-loaders/...``; rewrite to ``/snap/<name>/current/...``.
3. ``gdk-pixbuf-2.0/2.10.0/loaders.cache`` is generated for the staged loaders
   and rewritten to ``/snap/<name>/current/...``.
4. ``etc/fonts/helios-snap-fonts.conf`` substitutes ``@SNAP_NAME@``.
"""

from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
from pathlib import Path

_PT_LOAD = 1
_PT_NOTE = 4


def _resolve_within_prime(prime: Path, path: Path) -> Path:
    prime_resolved = prime.resolve()
    target = path.resolve()
    if not target.is_relative_to(prime_resolved):
        raise RuntimeError(f"Refusing to modify path outside prime root: {target}")
    return target


def relocate_webkit(prime: Path, snap_name: str, arch_triplet: str) -> dict[str, str]:
    """Patch compiled-in WebKitGTK 6.0 helper paths to an exact-length snap symlink."""
    webkit_dir = prime / "usr" / "lib" / arch_triplet / "webkitgtk-6.0"
    web_process = webkit_dir / "WebKitWebProcess"
    if not web_process.is_file():
        raise RuntimeError(f"Missing staged WebKitWebProcess: {web_process}")

    lib_link = prime / "usr" / "lib" / arch_triplet / "libwebkitgtk-6.0.so.4"
    if not lib_link.exists():
        raise RuntimeError(f"Missing staged libwebkitgtk-6.0.so.4: {lib_link}")
    lib_path = _resolve_within_prime(prime, lib_link)

    old_exec = f"/usr/lib/{arch_triplet}/webkitgtk-6.0".encode("ascii")
    old_bundle = f"/usr/lib/{arch_triplet}/webkitgtk-6.0/injected-bundle/".encode("ascii")
    prefix = f"/snap/{snap_name}/current/lib/".encode("ascii")

    pad_len = len(old_exec) - len(prefix)
    if pad_len < 3:
        raise RuntimeError(
            f"Snap name {snap_name!r} is too long for exact-length WebKit relocation "
            f"(prefix={len(prefix)} bytes, target={len(old_exec)} bytes)"
        )
    link_name = ("wk6" + "0" * (pad_len - 3)).encode("ascii")
    new_exec = prefix + link_name
    new_bundle = new_exec + b"/injected-bundle/"

    if len(new_exec) != len(old_exec) or len(new_bundle) != len(old_bundle):
        raise AssertionError("Relocated WebKit paths do not match original byte lengths")

    lib_dir = prime / "lib"
    lib_dir.mkdir(parents=True, exist_ok=True)
    symlink_path = lib_dir / link_name.decode("ascii")
    rel_target = os.path.relpath(webkit_dir, start=lib_dir)
    if symlink_path.is_symlink() or symlink_path.exists():
        symlink_path.unlink()
    symlink_path.symlink_to(rel_target)

    payload = lib_path.read_bytes()
    exec_needle = old_exec + b"\x00"
    bundle_needle = old_bundle + b"\x00"
    exec_count = payload.count(exec_needle)
    bundle_count = payload.count(bundle_needle)
    if exec_count != 1 or bundle_count != 1:
        raise RuntimeError(
            f"Unexpected WebKit path counts in {lib_path.name}: "
            f"exec={exec_count} (expected 1), bundle={bundle_count} (expected 1)"
        )

    patched = payload.replace(exec_needle, new_exec + b"\x00", 1).replace(
        bundle_needle, new_bundle + b"\x00", 1
    )
    if len(patched) != len(payload):
        raise RuntimeError("WebKit binary length changed during in-place relocation")

    # Preserve existing file mode while writing atomically.
    mode = lib_path.stat().st_mode
    tmp_path = lib_path.with_name(lib_path.name + ".relocate-tmp")
    tmp_path.write_bytes(patched)
    os.chmod(tmp_path, mode)
    tmp_path.replace(lib_path)

    return {
        "library": str(lib_path.relative_to(prime.resolve())),
        "symlink": str(symlink_path.relative_to(prime)),
        "target": rel_target,
        "exec_path": new_exec.decode("ascii"),
        "bundle_path": new_bundle.decode("ascii"),
    }


def relocate_glycin(prime: Path, snap_name: str) -> list[str]:
    """Rewrite Glycin loader Exec= paths from /usr/libexec to /snap/<name>/current."""
    glycin_root = prime / "usr" / "share" / "glycin-loaders"
    if not glycin_root.is_dir():
        raise RuntimeError(f"Missing staged glycin-loaders directory: {glycin_root}")

    old_prefix = "Exec=/usr/libexec/glycin-loaders/"
    new_prefix = f"Exec=/snap/{snap_name}/current/usr/libexec/glycin-loaders/"
    rewritten: list[str] = []

    for conf in sorted(glycin_root.glob("**/conf.d/*.conf")):
        text = conf.read_text(encoding="utf-8")
        if old_prefix in text:
            conf.write_text(text.replace(old_prefix, new_prefix), encoding="utf-8")
            rewritten.append(str(conf.relative_to(prime)))

    if not rewritten:
        raise RuntimeError(f"No Glycin loader configs rewritten under {glycin_root}")
    return rewritten


def relocate_gdk_pixbuf(
    prime: Path,
    snap_name: str,
    arch_triplet: str,
    query_loaders: Path | None = None,
) -> Path:
    """Generate loaders.cache for staged gdk-pixbuf loaders with /snap/<name>/current paths."""
    loaders_dir = prime / "usr" / "lib" / arch_triplet / "gdk-pixbuf-2.0" / "2.10.0" / "loaders"
    loader_sos = sorted(loaders_dir.glob("*.so"))
    if not loader_sos:
        raise RuntimeError(f"No staged gdk-pixbuf loaders found under {loaders_dir}")

    tool = query_loaders or Path(f"/usr/lib/{arch_triplet}/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders")
    if not tool.is_file():
        raise RuntimeError(f"Missing gdk-pixbuf-query-loaders executable: {tool}")

    env = os.environ.copy()
    staged_lib = str(prime / "usr" / "lib" / arch_triplet)
    existing_ld = env.get("LD_LIBRARY_PATH", "")
    env["LD_LIBRARY_PATH"] = f"{staged_lib}:{existing_ld}" if existing_ld else staged_lib

    proc = subprocess.run(
        [str(tool), *(str(so) for so in loader_sos)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"gdk-pixbuf-query-loaders failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )

    snap_prefix = f"/snap/{snap_name}/current"
    prime_str = str(prime.resolve()).rstrip("/")
    raw_prime_str = str(prime).rstrip("/")
    cache_text = proc.stdout.replace(prime_str, snap_prefix).replace(raw_prime_str, snap_prefix)

    if f'"{snap_prefix}/usr/lib/{arch_triplet}/gdk-pixbuf-2.0/2.10.0/loaders/' not in cache_text:
        raise RuntimeError("Generated gdk-pixbuf loaders.cache contains no relocated snap loaders")

    cache_path = loaders_dir.parent / "loaders.cache"
    cache_path.write_text(cache_text, encoding="utf-8")
    return cache_path


def render_fontconfig(prime: Path, snap_name: str) -> Path:
    """Materialize etc/fonts/helios-snap-fonts.conf with the exact snap name."""
    template = prime / "etc" / "fonts" / "helios-snap-fonts.conf.in"
    if not template.is_file():
        raise RuntimeError(f"Missing fontconfig template: {template}")
    rendered = template.read_text(encoding="utf-8").replace("@SNAP_NAME@", snap_name)
    out_path = prime / "etc" / "fonts" / "helios-snap-fonts.conf"
    out_path.write_text(rendered, encoding="utf-8")
    template.unlink()
    return out_path


def verify_elf_notes_mapped(elf_path: Path) -> int:
    """Verify every ELF64 PT_NOTE segment lies inside a mapped PT_LOAD segment.

    Mesa's ``build_id_find_nhdr_callback`` iterates ``PT_NOTE`` via
    ``dl_iterate_phdr``; ``patchelf`` can shift program headers and leave
    ``PT_NOTE`` pointing outside any ``PT_LOAD`` mapping, causing SIGSEGV.
    """
    with elf_path.open("rb") as stream:
        ehdr = stream.read(64)
        if len(ehdr) < 64 or ehdr[:4] != b"\x7fELF" or ehdr[4] != 2 or ehdr[5] != 1:
            raise RuntimeError(f"Expected 64-bit little-endian ELF: {elf_path}")
        e_phoff = struct.unpack_from("<Q", ehdr, 32)[0]
        e_phentsize, e_phnum = struct.unpack_from("<HH", ehdr, 54)
        if e_phentsize < 56 or e_phnum == 0:
            raise RuntimeError(f"Invalid ELF program headers in {elf_path}")
        stream.seek(e_phoff)
        phdrs = stream.read(e_phentsize * e_phnum)

    loads: list[tuple[int, int]] = []
    notes: list[tuple[int, int]] = []
    for index in range(e_phnum):
        offset = index * e_phentsize
        p_type, _flags, _p_off, p_vaddr, _p_paddr, _p_filesz, p_memsz = struct.unpack_from(
            "<IIQQQQQ", phdrs, offset
        )
        if p_type == _PT_LOAD and p_memsz > 0:
            loads.append((p_vaddr, p_vaddr + p_memsz))
        elif p_type == _PT_NOTE and p_memsz > 0:
            notes.append((p_vaddr, p_vaddr + p_memsz))

    if not notes:
        raise RuntimeError(f"No PT_NOTE segments found in {elf_path}")
    for note_start, note_end in notes:
        if not any(load_start <= note_start and note_end <= load_end for load_start, load_end in loads):
            raise RuntimeError(
                f"Corrupted PT_NOTE segment [{hex(note_start)}, {hex(note_end)}) "
                f"outside PT_LOAD mappings in {elf_path}"
            )
    return len(notes)


def verify_mesa_build_ids(prime: Path, arch_triplet: str) -> list[str]:
    """Fail the build if patchelf corrupted PT_NOTE on libgallium or libLLVM."""
    lib_dir = prime / "usr" / "lib" / arch_triplet
    checked: list[str] = []
    seen: set[Path] = set()
    for pattern in ("libgallium-*.so", "libLLVM*.so*"):
        for candidate in sorted(lib_dir.glob(pattern)):
            if not candidate.is_file():
                continue
            resolved = candidate.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            verify_elf_notes_mapped(resolved)
            checked.append(resolved.name)
    return checked


def relocate_all(
    prime: Path,
    snap_name: str,
    arch_triplet: str,
    *,
    query_loaders: Path | None = None,
) -> dict[str, object]:
    webkit = relocate_webkit(prime, snap_name, arch_triplet)
    glycin = relocate_glycin(prime, snap_name)
    pixbuf = relocate_gdk_pixbuf(prime, snap_name, arch_triplet, query_loaders=query_loaders)
    fontconfig = render_fontconfig(prime, snap_name)
    mesa_checked = verify_mesa_build_ids(prime, arch_triplet)
    return {
        "webkit": webkit,
        "glycin_files": glycin,
        "pixbuf_cache": str(pixbuf.relative_to(prime)),
        "fontconfig": str(fontconfig.relative_to(prime)),
        "mesa_notes_verified": mesa_checked,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prime", type=Path, required=True)
    parser.add_argument("--snap-name", required=True)
    parser.add_argument("--arch-triplet", required=True)
    parser.add_argument("--query-loaders", type=Path, default=None)
    args = parser.parse_args(argv)

    summary = relocate_all(
        args.prime,
        args.snap_name,
        args.arch_triplet,
        query_loaders=args.query_loaders,
    )
    print(
        f"Relocated classic runtime for {args.snap_name} ({args.arch_triplet}): "
        f"webkit={summary['webkit']['exec_path']}, "
        f"glycin={len(summary['glycin_files'])} configs, "
        f"pixbuf={summary['pixbuf_cache']}, "
        f"fontconfig={summary['fontconfig']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
