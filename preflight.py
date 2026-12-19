#!/usr/bin/env python3
"""
BarrCreations Legacy-AMD Local AI Preflight Checker (preflight.py)

Answers "Will it run on my card?" before you download 14 GB of model.
Aligned with the RX 580 Vulkan Cheat Sheet (BarrCreations, 2026-12-19).

Trust guarantees:
  - Zero external dependencies (Python 3 standard library only).
  - Zero admin / root rights required.
  - Zero internet / network calls whatsoever. Only an optional local loopback
    check on 127.0.0.1:8080 to see if a server is already running locally.
  - Writes zero files to disk.

Usage:
  python3 preflight.py
  python3 preflight.py --demo 16
  python3 preflight.py --gpu "Radeon RX 580 Series" --vram 16 --ram 32
  python3 preflight.py --help
"""

from __future__ import annotations

import argparse
import ctypes
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

CONTROL_DECK_URL = "https://nickbarr3d.gumroad.com/l/control-deck"
HELP_GROUP_URL = "https://www.facebook.com/groups/2023985389006815"
GUMROAD_PROFILE_URL = "https://nickbarr3d.gumroad.com"

LAUNCH_NO_LORA = (
    "llama-server -m <model.gguf> --jinja -ngl 999 -c 8192 "
    "--host 127.0.0.1 --port 8080"
)
LAUNCH_WITH_LORA = (
    "llama-server -m <model.gguf> --jinja -ngl 999 -c 4096 "
    "--lora <adapter.gguf> --host 127.0.0.1 --port 8080"
)

POLARIS_PATTERN = re.compile(
    r"\b(rx\s*(470|480|570|580|590)|polaris|gfx803)\b",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Terminal color helpers
# ---------------------------------------------------------------------------


def _enable_windows_vt() -> bool:
    """Safely attempt to enable ANSI/VT escape sequences on Windows consoles."""
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        if handle in (0, -1):
            return False
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)) == 0:
            return False
        ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        return (
            kernel32.SetConsoleMode(
                handle, mode.value | ENABLE_VIRTUAL_TERMINAL_PROCESSING
            )
            != 0
        )
    except Exception:
        return False


class Palette:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled

    def _wrap(self, code: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\033[{code}m{text}\033[0m"

    def bold(self, text: str) -> str:
        return self._wrap("1", text)

    def dim(self, text: str) -> str:
        return self._wrap("2", text)

    def green(self, text: str) -> str:
        return self._wrap("32;1", text)

    def yellow(self, text: str) -> str:
        return self._wrap("33;1", text)

    def red(self, text: str) -> str:
        return self._wrap("31;1", text)

    def cyan(self, text: str) -> str:
        return self._wrap("36;1", text)

    def status_tag(self, level: str) -> str:
        padded = f"[{level:<4}]"
        if level == "PASS":
            return self.green(padded)
        if level == "WARN":
            return self.yellow(padded)
        if level == "FAIL":
            return self.red(padded)
        return self.cyan(padded)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------


@dataclass
class PreflightResult:
    os_label: str = "Unknown"
    gpu_name: Optional[str] = None
    vram_gb: Optional[float] = None
    vram_source: str = "not detected"
    ram_total_gb: Optional[float] = None
    ram_avail_gb: Optional[float] = None
    avx2: Optional[bool] = None
    avx2_detail: str = "not detected"
    vulkan_ok: Optional[bool] = None
    vulkan_detail: str = "vulkaninfo not found"
    llama_server_path: Optional[str] = None
    llama_version: Optional[str] = None
    llama_devices: List[str] = field(default_factory=list)
    port_8080_busy: Optional[bool] = None
    is_demo: bool = False
    notes: List[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Safe subprocess & system helpers
# ---------------------------------------------------------------------------


def _run_cmd(cmd: List[str], timeout: float = 5.0) -> Tuple[int, str]:
    """Run a local command safely with timeout and no shell injection."""
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, (proc.stdout or "").strip()
    except Exception:
        return -1, ""


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception:
        return None


def _is_polaris(gpu_name: Optional[str]) -> bool:
    return bool(gpu_name and POLARIS_PATTERN.search(gpu_name))


def _check_port_8080_local() -> Optional[bool]:
    """Check strictly local loopback 127.0.0.1:8080 (never touches internet)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.3)
    try:
        return sock.connect_ex(("127.0.0.1", 8080)) == 0
    except Exception:
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Hardware detection: GPU + VRAM
# ---------------------------------------------------------------------------


def _detect_gpu_windows() -> Tuple[Optional[str], Optional[float], str]:
    """Detect GPU name and >4 GB accurate VRAM via PowerShell / registry."""
    # Query registry qwMemorySize first (64-bit QWORD, accurate for 8/12/16 GB
    # Polaris cards where Win32_VideoController.AdapterRAM caps at ~4 GB).
    ps_script = (
        "$adapters = Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue; "
        "$reg = Get-ItemProperty "
        "'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' "
        "-ErrorAction SilentlyContinue; "
        "foreach ($a in $adapters) { "
        "  $ram = [uint64]($a.AdapterRAM); "
        "  $desc = $a.Name; "
        "  $match = $reg | Where-Object { $_.DriverDesc -eq $desc } | Select-Object -First 1; "
        "  $qw = 0; "
        "  if ($match -and $match.'HardwareInformation.qwMemorySize') { "
        "    $val = $match.'HardwareInformation.qwMemorySize'; "
        "    if ($val -is [byte[]]) { $qw = [BitConverter]::ToUInt64($val, 0) } "
        "    else { $qw = [uint64]$val } "
        "  } "
        "  $best = if ($qw -gt $ram) { $qw } else { $ram }; "
        "  Write-Output \"$desc|||$best|||$($qw -gt 0)\" "
        "}"
    )
    rc, out = _run_cmd(
        ["powershell", "-NoProfile", "-Command", ps_script], timeout=8.0
    )
    if rc != 0 or not out:
        return None, None, "detection failed"

    candidates: List[Tuple[float, str, str]] = []
    for line in out.splitlines():
        parts = line.strip().split("|||")
        if len(parts) != 3:
            continue
        name = parts[0].strip()
        try:
            bytes_val = int(parts[1].strip())
        except ValueError:
            bytes_val = 0
        used_qw = parts[2].strip().lower() == "true"
        vram_gb = bytes_val / (1024 ** 3) if bytes_val > 0 else 0.0
        src = "registry qwMemorySize" if used_qw else "Win32_VideoController"
        # Prefer discrete/AMD/larger VRAM GPUs over generic/virtual displays.
        score = vram_gb
        if _is_polaris(name) or "radeon" in name.lower():
            score += 0.25
        if any(bad in name.lower() for bad in ("basic display", "virtual", "parsec")):
            score -= 100.0
        candidates.append((score, name, f"{vram_gb:.1f}|{src}"))

    if not candidates:
        return None, None, "no GPU reported"

    candidates.sort(key=lambda item: item[0], reverse=True)
    _, best_name, meta = candidates[0]
    vram_str, src = meta.split("|", 1)
    vram_val = float(vram_str)
    return (
        best_name or None,
        vram_val if vram_val > 0 else None,
        src if vram_val > 0 else "VRAM unknown",
    )


def _detect_gpu_linux() -> Tuple[Optional[str], Optional[float], str]:
    """Detect GPU name and VRAM on Linux via /sys/class/drm, nvidia-smi, lspci."""
    best_name: Optional[str] = None
    best_vram: Optional[float] = None
    source = "not detected"

    # 1) AMD / kernel DRM sysfs (accurate for >4 GB AMD Polaris cards)
    drm_root = "/sys/class/drm"
    if os.path.isdir(drm_root):
        try:
            entries = sorted(os.listdir(drm_root))
        except Exception:
            entries = []
        for entry in entries:
            if not re.match(r"^card\d+$", entry):
                continue
            vram_path = os.path.join(drm_root, entry, "device", "mem_info_vram_total")
            raw = _read_text(vram_path)
            if raw and raw.strip().isdigit():
                gb = int(raw.strip()) / (1024 ** 3)
                if best_vram is None or gb > best_vram:
                    best_vram = gb
                    source = "sysfs"

    # 2) nvidia-smi (if present)
    if shutil.which("nvidia-smi"):
        rc, out = _run_cmd(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total",
                "--format=csv,noheader,nounits",
            ],
            timeout=4.0,
        )
        if rc == 0 and out:
            line = out.splitlines()[0]
            parts = [p.strip() for p in line.split(",")]
            if len(parts) == 2:
                try:
                    nv_gb = float(parts[1]) / 1024.0
                    if best_vram is None or nv_gb > best_vram:
                        best_name = parts[0]
                        best_vram = nv_gb
                        source = "nvidia-smi"
                except ValueError:
                    pass

    # 3) lspci for readable GPU model name
    if shutil.which("lspci") and not best_name:
        rc, out = _run_cmd(["lspci"], timeout=4.0)
        if rc == 0 and out:
            gpu_lines = [
                ln.split(":", 2)[-1].strip()
                for ln in out.splitlines()
                if any(tag in ln for tag in ("VGA compatible controller", "Display controller", "3D controller"))
            ]
            if gpu_lines:
                # Prefer AMD/Polaris or discrete over generic/virtual
                gpu_lines.sort(
                    key=lambda s: (
                        1 if _is_polaris(s) or "amd" in s.lower() or "radeon" in s.lower() else 0,
                        0 if any(x in s.lower() for x in ("virtio", "llvmpipe", "aspeed")) else 1,
                    ),
                    reverse=True,
                )
                best_name = gpu_lines[0]
                if best_vram is None:
                    source = "lspci (VRAM unknown)"

    return best_name, best_vram, source


def _detect_gpu_macos() -> Tuple[Optional[str], Optional[float], str]:
    """Detect GPU name and VRAM on macOS via system_profiler."""
    if not shutil.which("system_profiler"):
        return None, None, "system_profiler not found"
    rc, out = _run_cmd(["system_profiler", "SPDisplaysDataType"], timeout=8.0)
    if rc != 0 or not out:
        return None, None, "detection failed"

    name: Optional[str] = None
    vram_gb: Optional[float] = None
    for line in out.splitlines():
        s = line.strip()
        if s.startswith("Chipset Model:") and not name:
            name = s.split(":", 1)[1].strip()
        elif ("VRAM" in s and ":" in s) and vram_gb is None:
            m = re.search(r"(\d+(?:\.\d+)?)\s*(GB|MB)", s, re.IGNORECASE)
            if m:
                val = float(m.group(1))
                vram_gb = val / 1024.0 if m.group(2).upper() == "MB" else val
    if name:
        src = "system_profiler" if vram_gb is not None else "system_profiler (VRAM shared/unknown)"
        return name, vram_gb, src
    return None, None, "no GPU reported"


def detect_gpu() -> Tuple[Optional[str], Optional[float], str]:
    if sys.platform == "win32":
        return _detect_gpu_windows()
    if sys.platform == "darwin":
        return _detect_gpu_macos()
    return _detect_gpu_linux()


# ---------------------------------------------------------------------------
# Hardware detection: RAM & CPU AVX2
# ---------------------------------------------------------------------------


def detect_ram() -> Tuple[Optional[float], Optional[float]]:
    if sys.platform == "win32":
        ps = (
            "$os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue; "
            "if ($os) { Write-Output \"$($os.TotalVisibleMemorySize)|$($os.FreePhysicalMemory)\" }"
        )
        rc, out = _run_cmd(["powershell", "-NoProfile", "-Command", ps], timeout=6.0)
        if rc == 0 and "|" in out:
            parts = out.splitlines()[0].split("|")
            try:
                total = int(parts[0].strip()) / (1024 ** 2)
                avail = int(parts[1].strip()) / (1024 ** 2)
                return total, avail
            except ValueError:
                return None, None
        return None, None

    if sys.platform == "darwin":
        rc, out = _run_cmd(["sysctl", "-n", "hw.memsize"], timeout=4.0)
        total = None
        if rc == 0 and out.strip().isdigit():
            total = int(out.strip()) / (1024 ** 3)
        return total, None

    # Linux /proc/meminfo
    text = _read_text("/proc/meminfo")
    if not text:
        return None, None
    total = avail = None
    for line in text.splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                total = int(parts[1]) / (1024 ** 2)
        elif line.startswith("MemAvailable:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                avail = int(parts[1]) / (1024 ** 2)
    return total, avail


def detect_avx2() -> Tuple[Optional[bool], str]:
    if sys.platform == "win32":
        try:
            # PF_AVX2_INSTRUCTIONS_AVAILABLE == 40 on Windows 10+
            has_avx2 = bool(ctypes.windll.kernel32.IsProcessorFeaturePresent(40))
            return has_avx2, "Windows IsProcessorFeaturePresent(40)"
        except Exception:
            return None, "could not query CPU features"

    if sys.platform == "darwin":
        feats = ""
        for key in ("machdep.cpu.features", "machdep.cpu.leaf7_features"):
            rc, out = _run_cmd(["sysctl", "-n", key], timeout=3.0)
            if rc == 0 and out:
                feats += " " + out.upper()
        if feats.strip():
            has = "AVX2" in feats.split()
            return has, "sysctl"
        return None, "sysctl unavailable (Apple Silicon uses ARM)"

    # Linux /proc/cpuinfo
    text = _read_text("/proc/cpuinfo")
    if not text:
        return None, "/proc/cpuinfo unreadable"
    for line in text.splitlines():
        if line.lower().startswith("flags"):
            flags = line.split(":", 1)[1].lower().split()
            return ("avx2" in flags), "/proc/cpuinfo"
    return None, "flags line not found"


# ---------------------------------------------------------------------------
# Vulkan & llama-server checks
# ---------------------------------------------------------------------------


def detect_vulkan_and_llama(llama_arg: Optional[str]) -> Tuple[Optional[bool], str, Optional[str], Optional[str], List[str]]:
    vulkan_ok: Optional[bool] = None
    vulkan_detail = "vulkaninfo not found on PATH"

    if shutil.which("vulkaninfo"):
        rc, out = _run_cmd(["vulkaninfo", "--summary"], timeout=6.0)
        if rc == 0 and out:
            names = []
            for line in out.splitlines():
                if "deviceName" in line and "=" in line:
                    names.append(line.split("=", 1)[1].strip())
            if names:
                vulkan_ok = True
                vulkan_detail = ", ".join(names[:2])
            else:
                vulkan_ok = True
                vulkan_detail = "Vulkan runtime detected"
        else:
            vulkan_ok = False
            vulkan_detail = "vulkaninfo failed (missing driver/runtime?)"

    llama_path: Optional[str] = None
    if llama_arg:
        llama_path = llama_arg if os.path.exists(llama_arg) else shutil.which(llama_arg)
    else:
        llama_path = shutil.which("llama-server")

    llama_version: Optional[str] = None
    devices: List[str] = []
    if llama_path:
        rc_v, out_v = _run_cmd([llama_path, "--version"], timeout=5.0)
        if rc_v == 0 and out_v:
            first = out_v.splitlines()[0].strip()
            llama_version = first[:70]
        rc_d, out_d = _run_cmd([llama_path, "--list-devices"], timeout=6.0)
        if rc_d == 0 and out_d:
            for line in out_d.splitlines():
                s = line.strip()
                if s and not s.lower().startswith("available devices"):
                    devices.append(s)

    return vulkan_ok, vulkan_detail, llama_path, llama_version, devices


# ---------------------------------------------------------------------------
# Verdict / VRAM math logic (aligned with RX 580 Vulkan Cheat Sheet)
# ---------------------------------------------------------------------------


def evaluate_tier(vram_gb: Optional[float]) -> Tuple[str, str, str, str, List[str]]:
    """
    Return (level, badge, headline, detail, launch_lines).
    Exact alignment with BarrCreations RX 580 Vulkan Cheat Sheet.
    """
    if vram_gb is None:
        return (
            "WARN",
            "UNKNOWN",
            "VRAM not detected — re-run with --vram <GB> or enter it manually.",
            "Rule: model file + KV cache for context + ~1 GB overhead <= VRAM GB.",
            [],
        )

    if vram_gb >= 15.5:
        return (
            "PASS",
            "FIELD-TESTED",
            "Ember 30B Q3_K_M fits (8192 ctx no LoRA / 4096 ctx with LoRA).",
            "Above 8192 ctx risks spill/OOM (GUIDANCE). Math: ~14 GB model + KV + ~1 GB <= VRAM.",
            [
                f"No LoRA (8192): {LAUNCH_NO_LORA}",
                f"LoRA    (4096): {LAUNCH_WITH_LORA}",
            ],
        )

    if vram_gb >= 11.0:
        return (
            "WARN",
            "GUIDANCE",
            "12 GB tier: 30B Q3_K_M is very tight or spills into system RAM.",
            "Try IQ2/IQ3 quants or smaller 14B/7B models. Not yet field-tested on this rig.",
            [],
        )

    return (
        "FAIL",
        "GUIDANCE",
        f"{vram_gb:.0f} GB tier: 30B Q3_K_M does not fit in VRAM.",
        "Suggest 7B-8B Q4_K_M or smaller models. Not yet field-tested on this rig.",
        [],
    )


# ---------------------------------------------------------------------------
# Demo rigs
# ---------------------------------------------------------------------------


def build_demo_result(tier: str) -> PreflightResult:
    if tier == "16":
        return PreflightResult(
            os_label="Windows 11 (DEMO)",
            gpu_name="Radeon RX 580 Series (modded 16 GB)",
            vram_gb=16.0,
            vram_source="registry qwMemorySize [demo]",
            ram_total_gb=32.0,
            ram_avail_gb=24.1,
            avx2=True,
            avx2_detail="demo",
            vulkan_ok=True,
            vulkan_detail="Radeon RX 580 Series (Vulkan 1.3)",
            llama_server_path="llama-server.exe",
            llama_version="build b4500+ Vulkan (demo)",
            llama_devices=["Vulkan0: Radeon RX 580 Series (16384 MiB)"],
            port_8080_busy=False,
            is_demo=True,
        )
    if tier == "12":
        return PreflightResult(
            os_label="Linux (DEMO)",
            gpu_name="AMD Radeon RX 6700 XT / 12 GB (demo)",
            vram_gb=12.0,
            vram_source="sysfs [demo]",
            ram_total_gb=32.0,
            ram_avail_gb=22.0,
            avx2=True,
            avx2_detail="demo",
            vulkan_ok=True,
            vulkan_detail="AMD Radeon Graphics (Vulkan)",
            llama_server_path="llama-server",
            llama_version="build b4500+ Vulkan (demo)",
            llama_devices=["Vulkan0: 12 GB GPU (12288 MiB)"],
            port_8080_busy=False,
            is_demo=True,
        )
    return PreflightResult(
        os_label="Windows 10 (DEMO)",
        gpu_name="Radeon RX 580 Series (stock 8 GB)",
        vram_gb=8.0,
        vram_source="registry qwMemorySize [demo]",
        ram_total_gb=16.0,
        ram_avail_gb=10.5,
        avx2=False,
        avx2_detail="demo (legacy CPU)",
        vulkan_ok=True,
        vulkan_detail="Radeon RX 580 Series (Vulkan 1.3)",
        llama_server_path=None,
        llama_version=None,
        llama_devices=[],
        port_8080_busy=True,
        is_demo=True,
    )


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def render_report(res: PreflightResult, pal: Palette) -> str:
    lines: List[str] = []
    mode_tag = " [DEMO]" if res.is_demo else ""
    lines.append(
        pal.bold(f"=== BarrCreations Legacy-AMD AI Preflight{mode_tag} ===")
        + f"  ({res.os_label})"
    )

    # 1) GPU & VRAM
    if res.gpu_name and res.vram_gb is not None:
        gpu_line = f"{res.gpu_name} | {res.vram_gb:.1f} GB VRAM ({res.vram_source})"
        gpu_lvl = "PASS"
    elif res.gpu_name:
        gpu_line = f"{res.gpu_name} | VRAM unknown ({res.vram_source})"
        gpu_lvl = "WARN"
    else:
        gpu_line = "Not detected (use --gpu / --vram)"
        gpu_lvl = "WARN"
    lines.append(f"{pal.status_tag(gpu_lvl)} GPU     : {gpu_line}")

    # 2) Vulkan & llama-server
    if res.vulkan_ok is True:
        vk_lvl, vk_msg = "PASS", res.vulkan_detail
    elif res.vulkan_ok is False:
        vk_lvl, vk_msg = "WARN", res.vulkan_detail
    else:
        vk_lvl, vk_msg = "WARN", res.vulkan_detail
    lines.append(f"{pal.status_tag(vk_lvl)} Vulkan  : {vk_msg}")

    if res.llama_server_path:
        dev_str = res.llama_devices[0] if res.llama_devices else "run --list-devices to verify GPU"
        ver_str = f" | {res.llama_version}" if res.llama_version else ""
        lines.append(f"{pal.status_tag('PASS')} llama   : {dev_str}{ver_str}")
    else:
        lines.append(
            f"{pal.status_tag('WARN')} llama   : llama-server not on PATH (pass --llama-server <path>)"
        )

    # 3) CPU AVX2
    if res.avx2 is True:
        lines.append(f"{pal.status_tag('PASS')} AVX2    : Yes (standard AVX2 Vulkan build OK)")
    elif res.avx2 is False:
        lines.append(f"{pal.status_tag('WARN')} AVX2    : No (use a non-AVX2 build to avoid Illegal instruction)")
    else:
        lines.append(f"{pal.status_tag('WARN')} AVX2    : Unknown ({res.avx2_detail})")

    # 4) System RAM
    if res.ram_total_gb is not None:
        avail = f", {res.ram_avail_gb:.1f} GB free" if res.ram_avail_gb is not None else ""
        ram_lvl = "PASS" if res.ram_total_gb >= 15.5 else "WARN"
        lines.append(f"{pal.status_tag(ram_lvl)} RAM     : {res.ram_total_gb:.1f} GB total{avail}")
    else:
        lines.append(f"{pal.status_tag('WARN')} RAM     : Unknown (pass --ram <GB>)")

    # 5) Local port 8080 (loopback only)
    if res.port_8080_busy is True:
        lines.append(
            f"{pal.status_tag('WARN')} Port8080: Busy on 127.0.0.1 (stop old server or use --port 8081)"
        )
    elif res.port_8080_busy is False:
        lines.append(f"{pal.status_tag('PASS')} Port8080: Free on 127.0.0.1 (local check only, no internet)")
    else:
        lines.append(f"{pal.status_tag('WARN')} Port8080: Could not check local loopback")

    # 6) Failure flags / warnings
    if _is_polaris(res.gpu_name):
        lines.append(
            f"{pal.status_tag('WARN')} Polaris : ROCm/DirectML/ZLUDA are dead ends on gfx803 — use Vulkan!"
        )
    lines.append(
        f"{pal.status_tag('INFO')} Build   : If you see 'unknown model architecture', update llama.cpp."
    )

    # 7) VRAM math & verdict
    tier_lvl, badge, headline, detail, launch_lines = evaluate_tier(res.vram_gb)
    lines.append("")
    lines.append(
        pal.bold("Formula: ")
        + "model file + KV cache for context + ~1 GB overhead vs VRAM"
    )
    badge_fmt = pal.green(f"[{badge}]") if badge == "FIELD-TESTED" else pal.yellow(f"[{badge}]")
    lines.append(f"{pal.status_tag(tier_lvl)} Verdict : {badge_fmt} {headline}")
    lines.append(f"       {detail}")
    for ll in launch_lines:
        lines.append(f"       {pal.cyan('>')} {ll}")

    # 8) Copy-paste Facebook group summary block
    vram_s = f"{res.vram_gb:.1f} GB" if res.vram_gb is not None else "unknown"
    ram_s = f"{res.ram_total_gb:.1f} GB" if res.ram_total_gb is not None else "unknown"
    avx_s = "yes" if res.avx2 is True else ("no" if res.avx2 is False else "unknown")
    vk_s = "yes" if res.vulkan_ok is True else ("no" if res.vulkan_ok is False else "unknown")
    p8080_s = "busy" if res.port_8080_busy is True else ("free" if res.port_8080_busy is False else "unknown")
    gpu_s = res.gpu_name or "unknown"
    dev_short = res.llama_devices[0] if res.llama_devices else "not checked"

    lines.append("")
    lines.append("----- Copy/Paste for Facebook Help Group -----")
    lines.append(f"OS: {res.os_label} | GPU: {gpu_s} ({vram_s}) | RAM: {ram_s}")
    lines.append(f"Vulkan: {vk_s} | AVX2: {avx_s} | Port 8080: {p8080_s} | Verdict: {badge}")
    lines.append(f"llama.cpp device: {dev_short}")
    lines.append("----------------------------------------------")

    # 9) Footer links
    lines.append(
        pal.dim("Offline, zero deps, no admin, zero files written. ")
        + f"Deck: {CONTROL_DECK_URL}"
    )
    lines.append(f"Help Group: {HELP_GROUP_URL}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI & main
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "BarrCreations Legacy-AMD Local AI Preflight Checker. "
            "Zero external dependencies, no admin rights, NO internet calls "
            "(only an optional local 127.0.0.1:8080 port check), zero files written."
        )
    )
    parser.add_argument(
        "--demo",
        nargs="?",
        const="all",
        choices=["16", "12", "8", "all"],
        help="Run with fake rig profiles (16, 12, 8, or all). Default when flag present: all.",
    )
    parser.add_argument("--gpu", type=str, help="Override detected GPU model name.")
    parser.add_argument("--vram", type=float, help="Override detected VRAM in GB.")
    parser.add_argument("--ram", type=float, help="Override detected total system RAM in GB.")
    parser.add_argument(
        "--llama-server",
        dest="llama_server",
        type=str,
        help="Path to llama-server binary for --version and --list-devices checks.",
    )
    parser.add_argument(
        "--non-interactive",
        action="store_true",
        help="Never prompt for manual GPU/VRAM input if detection fails.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI color codes in output.",
    )
    return parser.parse_args(argv)


def _prompt_missing(res: PreflightResult) -> None:
    """Interactive fallback only when stdin is a tty and detection missed GPU/VRAM."""
    try:
        if not res.gpu_name:
            val = input("GPU not detected. Enter GPU model (or press Enter to skip): ").strip()
            if val:
                res.gpu_name = val
        if res.vram_gb is None:
            val = input("VRAM not detected. Enter VRAM in GB (e.g. 16, 12, 8) or Enter to skip: ").strip()
            if val:
                res.vram_gb = float(val)
                res.vram_source = "manual input"
    except (EOFError, KeyboardInterrupt, ValueError):
        pass


def main(argv: Optional[List[str]] = None) -> int:
    args = parse_args(argv)
    use_color = (not args.no_color) and sys.stdout.isatty() and _enable_windows_vt()
    pal = Palette(use_color)

    if args.demo:
        tiers = ["16", "12", "8"] if args.demo == "all" else [args.demo]
        for idx, tier in enumerate(tiers):
            if idx > 0:
                print("\n")
            print(render_report(build_demo_result(tier), pal))
        return 0

    os_label = f"{platform.system()} {platform.release()}".strip()
    gpu_name, vram_gb, vram_source = detect_gpu()
    ram_total, ram_avail = detect_ram()
    avx2, avx2_detail = detect_avx2()
    vk_ok, vk_detail, llama_path, llama_ver, llama_devs = detect_vulkan_and_llama(
        args.llama_server
    )
    port_busy = _check_port_8080_local()

    # Apply explicit CLI overrides
    if args.gpu:
        gpu_name = args.gpu
    if args.vram is not None:
        vram_gb = args.vram
        vram_source = "manual --vram"
    if args.ram is not None:
        ram_total = args.ram
        ram_avail = None

    res = PreflightResult(
        os_label=os_label,
        gpu_name=gpu_name,
        vram_gb=vram_gb,
        vram_source=vram_source,
        ram_total_gb=ram_total,
        ram_avail_gb=ram_avail,
        avx2=avx2,
        avx2_detail=avx2_detail,
        vulkan_ok=vk_ok,
        vulkan_detail=vk_detail,
        llama_server_path=llama_path,
        llama_version=llama_ver,
        llama_devices=llama_devs,
        port_8080_busy=port_busy,
        is_demo=False,
    )

    if not args.non_interactive and sys.stdin.isatty():
        if res.gpu_name is None or res.vram_gb is None:
            _prompt_missing(res)

    print(render_report(res, pal))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
