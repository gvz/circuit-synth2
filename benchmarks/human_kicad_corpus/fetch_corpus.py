#!/usr/bin/env python3
"""Download and curate a broad corpus of high-quality human-designed KiCad schematics.

Sources span KiCad official modern demos, Great Scott Gadgets, Glasgow Interface Explorer,
SparkFun (native KiCad), Olimex, Dangerous Prototypes (Bus Pirate 5), Antmicro, and
high-craft open-source MCU/power/audio reference boards.

Usage:
    python3 benchmarks/human_kicad_corpus/fetch_corpus.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, List, Optional

CORPUS_DIR = Path(__file__).resolve().parent
SCHEMATICS_DIR = CORPUS_DIR / "schematics"


@dataclass(frozen=True)
class LocalDemoSpec:
    id: str
    subdir: str
    filename: str
    demo_relpath: str
    domain: str
    description: str
    license: str
    upstream_url: str


@dataclass(frozen=True)
class GitHubSpec:
    id: str
    subdir: str
    filename: str
    repo: str
    path: str
    domain: str
    description: str
    license_fallback: str = "Unknown"


LOCAL_KICAD_DEMOS: List[LocalDemoSpec] = [
    LocalDemoSpec(
        id="kicad_royalblue54l_nrf54l15",
        subdir="kicad_demos",
        filename="royalblue54l_nrf54l15.kicad_sch",
        demo_relpath="royalblue54L_feather/sch/nRF54L15.kicad_sch",
        domain="mcu",
        description="KiCad 10 demo: Nordic nRF54L15 BLE SoC sheet",
        license="CC-BY-SA-4.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/royalblue54L_feather",
    ),
    LocalDemoSpec(
        id="kicad_royalblue54l_npm1300",
        subdir="kicad_demos",
        filename="royalblue54l_npm1300.kicad_sch",
        demo_relpath="royalblue54L_feather/sch/nPM1300.kicad_sch",
        domain="power",
        description="KiCad 10 demo: nPM1300 PMIC & battery charger sheet",
        license="CC-BY-SA-4.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/royalblue54L_feather",
    ),
    LocalDemoSpec(
        id="kicad_royalblue54l_debugger",
        subdir="kicad_demos",
        filename="royalblue54l_debugger.kicad_sch",
        demo_relpath="royalblue54L_feather/sch/Debugger.kicad_sch",
        domain="interface_usb",
        description="KiCad 10 demo: Onboard USB-C SWD debugger sheet",
        license="CC-BY-SA-4.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/royalblue54L_feather",
    ),
    LocalDemoSpec(
        id="kicad_tiny_tapeout_rp2040",
        subdir="kicad_demos",
        filename="tiny_tapeout_rp2040.kicad_sch",
        demo_relpath="tiny_tapeout/rp2040.kicad_sch",
        domain="mcu",
        description="KiCad 10 demo: Tiny Tapeout RP2040 controller sheet",
        license="Apache-2.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/tiny_tapeout",
    ),
    LocalDemoSpec(
        id="kicad_stickhub",
        subdir="kicad_demos",
        filename="stickhub.kicad_sch",
        demo_relpath="stickhub/StickHub.kicad_sch",
        domain="interface_usb",
        description="KiCad 10 demo: StickHub USB 2.0 hub",
        license="CERN-OHL-1.2",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/stickhub",
    ),
    LocalDemoSpec(
        id="kicad_multichannel_strip",
        subdir="kicad_demos",
        filename="multichannel_channel_strip.kicad_sch",
        demo_relpath="multichannel/channel_strip.kicad_sch",
        domain="analog_audio",
        description="KiCad 10 demo: Multichannel audio mixer op-amp channel strip",
        license="CC-BY-SA-4.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/multichannel",
    ),
    LocalDemoSpec(
        id="kicad_openair_solar",
        subdir="kicad_demos",
        filename="openair_solar_module.kicad_sch",
        demo_relpath="openair-max/Solar-Module.kicad_sch",
        domain="power",
        description="KiCad 10 demo: OpenAir Max solar power/charging module",
        license="CC-BY-SA-4.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/openair-max",
    ),
    LocalDemoSpec(
        id="kicad_cern_vme_power1",
        subdir="kicad_demos",
        filename="cern_vme_wren_power1.kicad_sch",
        demo_relpath="vme-wren/power-supply-1.kicad_sch",
        domain="power",
        description="KiCad 10 demo (CERN): VME-WREN switching power supply sheet",
        license="CERN-OHL-S-2.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/vme-wren",
    ),
    LocalDemoSpec(
        id="kicad_cern_vme_clocks",
        subdir="kicad_demos",
        filename="cern_vme_wren_clocks.kicad_sch",
        demo_relpath="vme-wren/clocks.kicad_sch",
        domain="digital_io",
        description="KiCad 10 demo (CERN): VME-WREN clock distribution sheet",
        license="CERN-OHL-S-2.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/vme-wren",
    ),
    LocalDemoSpec(
        id="kicad_ecc83_tube_amp",
        subdir="kicad_demos",
        filename="ecc83_tube_amp.kicad_sch",
        demo_relpath="ecc83/ecc83-pp_v2.kicad_sch",
        domain="analog_audio",
        description="KiCad 10 demo: ECC83 push-pull analog amplifier",
        license="CC-BY-SA-4.0",
        upstream_url="https://gitlab.com/kicad/code/kicad/-/tree/master/demos/ecc83",
    ),
]


GITHUB_SPECS: List[GitHubSpec] = [
    # --- Great Scott Gadgets (CERN-OHL-P-2.0) ---
    GitHubSpec(
        id="gsg_hackrf_pro_power",
        subdir="greatscottgadgets",
        filename="hackrf_pro_power.kicad_sch",
        repo="greatscottgadgets/hackrf-pro",
        path="power.kicad_sch",
        domain="power",
        description="Great Scott Gadgets HackRF Pro: multi-rail low-noise power regulation",
    ),
    GitHubSpec(
        id="gsg_hackrf_pro_usb",
        subdir="greatscottgadgets",
        filename="hackrf_pro_usb.kicad_sch",
        repo="greatscottgadgets/hackrf-pro",
        path="usb.kicad_sch",
        domain="interface_usb",
        description="Great Scott Gadgets HackRF Pro: USB-C & ESD protection",
    ),
    GitHubSpec(
        id="gsg_hackrf_pro_clock",
        subdir="greatscottgadgets",
        filename="hackrf_pro_clock.kicad_sch",
        repo="greatscottgadgets/hackrf-pro",
        path="clock.kicad_sch",
        domain="rf_sdr",
        description="Great Scott Gadgets HackRF Pro: RF clock generation & distribution",
    ),
    GitHubSpec(
        id="gsg_hackrf_pro_adc_dac",
        subdir="greatscottgadgets",
        filename="hackrf_pro_adc_dac.kicad_sch",
        repo="greatscottgadgets/hackrf-pro",
        path="adc-dac.kicad_sch",
        domain="analog_audio",
        description="Great Scott Gadgets HackRF Pro: high-speed ADC/DAC baseband converter",
    ),
    GitHubSpec(
        id="gsg_hackrf_pro_mcu",
        subdir="greatscottgadgets",
        filename="hackrf_pro_mcu.kicad_sch",
        repo="greatscottgadgets/hackrf-pro",
        path="mcu.kicad_sch",
        domain="mcu",
        description="Great Scott Gadgets HackRF Pro: ARM MCU subsystem",
    ),
    GitHubSpec(
        id="gsg_hackrf_pro_frontend",
        subdir="greatscottgadgets",
        filename="hackrf_pro_frontend.kicad_sch",
        repo="greatscottgadgets/hackrf-pro",
        path="frontend.kicad_sch",
        domain="rf_sdr",
        description="Great Scott Gadgets HackRF Pro: RF front-end switches & LNAs",
    ),
    GitHubSpec(
        id="gsg_cynthion_power",
        subdir="greatscottgadgets",
        filename="cynthion_power_supplies.kicad_sch",
        repo="greatscottgadgets/cynthion-hardware",
        path="power_supplies.kicad_sch",
        domain="power",
        description="Great Scott Gadgets Cynthion: switching & LDO power supplies",
    ),
    GitHubSpec(
        id="gsg_cynthion_type_c",
        subdir="greatscottgadgets",
        filename="cynthion_type_c.kicad_sch",
        repo="greatscottgadgets/cynthion-hardware",
        path="type_c.kicad_sch",
        domain="interface_usb",
        description="Great Scott Gadgets Cynthion: USB Type-C power & CC interface",
    ),
    GitHubSpec(
        id="gsg_cynthion_usb_phy",
        subdir="greatscottgadgets",
        filename="cynthion_usb_phy.kicad_sch",
        repo="greatscottgadgets/cynthion-hardware",
        path="usb_phy.kicad_sch",
        domain="interface_usb",
        description="Great Scott Gadgets Cynthion: high-speed USB ULPI PHY",
    ),
    GitHubSpec(
        id="gsg_cynthion_debugger",
        subdir="greatscottgadgets",
        filename="cynthion_debugger.kicad_sch",
        repo="greatscottgadgets/cynthion-hardware",
        path="debugger.kicad_sch",
        domain="mcu",
        description="Great Scott Gadgets Cynthion: onboard SAMD debug MCU",
    ),
    # --- Glasgow Interface Explorer (0BSD) ---
    GitHubSpec(
        id="glasgow_power",
        subdir="glasgow",
        filename="glasgow_revD1_power.kicad_sch",
        repo="GlasgowEmbedded/glasgow",
        path="hardware/boards/glasgow/revD1/power.kicad_sch",
        domain="power",
        description="Glasgow Interface Explorer revD1: multi-rail power supply & supervision",
    ),
    GitHubSpec(
        id="glasgow_usb",
        subdir="glasgow",
        filename="glasgow_revD1_usb.kicad_sch",
        repo="GlasgowEmbedded/glasgow",
        path="hardware/boards/glasgow/revD1/usb.kicad_sch",
        domain="interface_usb",
        description="Glasgow Interface Explorer revD1: USB-C & controller interface",
    ),
    GitHubSpec(
        id="glasgow_adc",
        subdir="glasgow",
        filename="glasgow_revD1_adc.kicad_sch",
        repo="GlasgowEmbedded/glasgow",
        path="hardware/boards/glasgow/revD1/adc.kicad_sch",
        domain="analog_audio",
        description="Glasgow Interface Explorer revD1: precision ADC & current sensing",
    ),
    GitHubSpec(
        id="glasgow_io_buffer",
        subdir="glasgow",
        filename="glasgow_revD1_io_buffer.kicad_sch",
        repo="GlasgowEmbedded/glasgow",
        path="hardware/boards/glasgow/revD1/io_buffer.kicad_sch",
        domain="digital_io",
        description="Glasgow Interface Explorer revD1: programmable I/O buffer bank",
    ),
    GitHubSpec(
        id="glasgow_level_shifters",
        subdir="glasgow",
        filename="glasgow_revD1_level_shifters.kicad_sch",
        repo="GlasgowEmbedded/glasgow",
        path="hardware/boards/glasgow/revD1/level_shifters.kicad_sch",
        domain="digital_io",
        description="Glasgow Interface Explorer revD1: bidirectional level shifters",
    ),
    # --- SparkFun Native KiCad ---
    GitHubSpec(
        id="sparkfun_rp2350_core",
        subdir="sparkfun",
        filename="rp2350_redboard_core.kicad_sch",
        repo="sparkfun/SparkFun_IoT_RedBoard-RP2350",
        path="Hardware/core.kicad_sch",
        domain="mcu",
        description="SparkFun IoT RedBoard RP2350: MCU core & wireless radio",
        license_fallback="CC-BY-SA-4.0",
    ),
    GitHubSpec(
        id="sparkfun_rp2350_power",
        subdir="sparkfun",
        filename="rp2350_redboard_power.kicad_sch",
        repo="sparkfun/SparkFun_IoT_RedBoard-RP2350",
        path="Hardware/power.kicad_sch",
        domain="power",
        description="SparkFun IoT RedBoard RP2350: USB-C, LiPo charger & 3.3V buck",
        license_fallback="CC-BY-SA-4.0",
    ),
    GitHubSpec(
        id="sparkfun_rp2350_peripherals",
        subdir="sparkfun",
        filename="rp2350_redboard_peripherals.kicad_sch",
        repo="sparkfun/SparkFun_IoT_RedBoard-RP2350",
        path="Hardware/peripherals.kicad_sch",
        domain="digital_io",
        description="SparkFun IoT RedBoard RP2350: Qwiic, microSD & headers",
        license_fallback="CC-BY-SA-4.0",
    ),
    GitHubSpec(
        id="sparkfun_thing_plus_esp32s3",
        subdir="sparkfun",
        filename="thing_plus_esp32s3.kicad_sch",
        repo="sparkfun/SparkFun_Thing_Plus_ESP32-S3",
        path="Hardware/SparkFun_Thing_Plus_ESP32-S3.kicad_sch",
        domain="mcu",
        description="SparkFun Thing Plus ESP32-S3: main MCU & power sheet",
        license_fallback="CC-BY-SA-4.0",
    ),
    GitHubSpec(
        id="sparkfun_xrp_core",
        subdir="sparkfun",
        filename="xrp_controller_core.kicad_sch",
        repo="sparkfun/SparkFun_XRP_Controller",
        path="Hardware/core.kicad_sch",
        domain="mcu",
        description="SparkFun XRP Robotics Controller: MCU core sheet",
        license_fallback="CC-BY-SA-4.0",
    ),
    GitHubSpec(
        id="sparkfun_xrp_power",
        subdir="sparkfun",
        filename="xrp_controller_power.kicad_sch",
        repo="sparkfun/SparkFun_XRP_Controller",
        path="Hardware/power.kicad_sch",
        domain="power",
        description="SparkFun XRP Robotics Controller: motor & logic power regulation",
        license_fallback="CC-BY-SA-4.0",
    ),
    # --- Olimex Native KiCad ---
    GitHubSpec(
        id="olimex_poev3",
        subdir="olimex",
        filename="poev3_rev_a.kicad_sch",
        repo="OLIMEX/POEv3",
        path="Hardware/POEv3 hardware revision A/POEv3_Rev_A.kicad_sch",
        domain="power",
        description="Olimex POEv3 Rev A: isolated Power-over-Ethernet PD module",
    ),
    GitHubSpec(
        id="olimex_usb_serial_l",
        subdir="olimex",
        filename="usb_serial_l_rev_b.kicad_sch",
        repo="OLIMEX/USB-SERIAL-L",
        path="HARDWARE/USB-SERIAL-L_Rev_B/USB-SERIAL-L_Rev_B.kicad_sch",
        domain="interface_usb",
        description="Olimex USB-SERIAL-L Rev B: USB-to-UART serial converter",
    ),
    # --- Dangerous Prototypes Bus Pirate 5 (MIT) ---
    GitHubSpec(
        id="bp5_micro_rp2040",
        subdir="buspirate5",
        filename="bp5_micro_rp2040.kicad_sch",
        repo="DangerousPrototypes/BusPirate5-hardware",
        path="bus_pirate_pcb/5-REV10A/micro-rp2040.kicad_sch",
        domain="mcu",
        description="Bus Pirate 5 Rev10A: RP2040 MCU, flash, USB-C & clock",
    ),
    GitHubSpec(
        id="bp5_current_limiter",
        subdir="buspirate5",
        filename="bp5_current_limiter.kicad_sch",
        repo="DangerousPrototypes/BusPirate5-hardware",
        path="bus_pirate_pcb/5-REV10A/bpu-current_limiter.kicad_sch",
        domain="power",
        description="Bus Pirate 5 Rev10A: programmable voltage/current limiter",
    ),
    GitHubSpec(
        id="bp5_iobuffer",
        subdir="buspirate5",
        filename="bp5_iobuffer.kicad_sch",
        repo="DangerousPrototypes/BusPirate5-hardware",
        path="bus_pirate_pcb/5-REV10A/bpu-iobufffer.kicad_sch",
        domain="digital_io",
        description="Bus Pirate 5 Rev10A: level-shifted bidirectional I/O buffers",
    ),
    # --- Antmicro (Apache-2.0) ---
    GitHubSpec(
        id="antmicro_stm32h7_power",
        subdir="antmicro",
        filename="stm32h7_power.kicad_sch",
        repo="antmicro/stm32h7-hdmi-board",
        path="power.kicad_sch",
        domain="power",
        description="Antmicro STM32H7 HDMI board: multi-rail buck/LDO power tree",
    ),
    GitHubSpec(
        id="antmicro_stm32h7_audio",
        subdir="antmicro",
        filename="stm32h7_audio.kicad_sch",
        repo="antmicro/stm32h7-hdmi-board",
        path="audio.kicad_sch",
        domain="analog_audio",
        description="Antmicro STM32H7 HDMI board: audio codec & analog I/O",
    ),
    GitHubSpec(
        id="antmicro_stm32h7_canbus",
        subdir="antmicro",
        filename="stm32h7_canbus_gpio.kicad_sch",
        repo="antmicro/stm32h7-hdmi-board",
        path="canbus_gpio.kicad_sch",
        domain="digital_io",
        description="Antmicro STM32H7 HDMI board: CAN transceiver & GPIO",
    ),
    GitHubSpec(
        id="antmicro_stm32h7_ethernet",
        subdir="antmicro",
        filename="stm32h7_ethernet.kicad_sch",
        repo="antmicro/stm32h7-hdmi-board",
        path="ethernet.kicad_sch",
        domain="interface_usb",
        description="Antmicro STM32H7 HDMI board: RMII Ethernet PHY & magnetics",
    ),
    GitHubSpec(
        id="antmicro_stm32h7_usb",
        subdir="antmicro",
        filename="stm32h7_usb.kicad_sch",
        repo="antmicro/stm32h7-hdmi-board",
        path="usb.kicad_sch",
        domain="interface_usb",
        description="Antmicro STM32H7 HDMI board: USB-C OTG & ESD protection",
    ),
    # --- High-Craft Open Reference Boards (MCU / Power / Audio) ---
    GitHubSpec(
        id="easyduino_esp32s3",
        subdir="reference_boards",
        filename="easyduino_esp32s3.kicad_sch",
        repo="Hanqaqa/Easyduino",
        path="ESP32S3/Easyduino_ESP32S3.kicad_sch",
        domain="mcu",
        description="Easyduino: 4-layer ESP32-S3 devboard with USB-C",
    ),
    GitHubSpec(
        id="easyduino_rp2040",
        subdir="reference_boards",
        filename="easyduino_rp2040.kicad_sch",
        repo="Hanqaqa/Easyduino",
        path="Raspberry Pi Pico 2040/Easyduino_RP2040.kicad_sch",
        domain="mcu",
        description="Easyduino: 4-layer RP2040 devboard with USB-C",
    ),
    GitHubSpec(
        id="easyduino_stm32f103",
        subdir="reference_boards",
        filename="easyduino_stm32f103.kicad_sch",
        repo="Hanqaqa/Easyduino",
        path="STM32F103 Bluepill/Easyduino_STM32F103.kicad_sch",
        domain="mcu",
        description="Easyduino: 4-layer STM32F103 Bluepill redesign with USB-C",
    ),
    GitHubSpec(
        id="circuitstate_mitayi_pico",
        subdir="reference_boards",
        filename="mitayi_pico_d1.kicad_sch",
        repo="CIRCUITSTATE/Mitayi-Pico-D1",
        path="Mitayi-Pico-D1.kicad_sch",
        domain="mcu",
        description="CIRCUITSTATE Mitayi-Pico-D1: KiCad 9 RP2040 devboard",
    ),
    GitHubSpec(
        id="janelia_rp2040_minimal",
        subdir="reference_boards",
        filename="janelia_rp2040_minimal.kicad_sch",
        repo="janelia-kicad/RP2040_minimal",
        path="RP2040_minimal_r2/RP2040_minimal_r2.kicad_sch",
        domain="mcu",
        description="Janelia Research Campus: minimal RP2040 reference design",
        license_fallback="BSD-3-Clause",
    ),
    GitHubSpec(
        id="unexpectedmaker_nanos3_carrier",
        subdir="reference_boards",
        filename="unexpectedmaker_nanos3_carrier.kicad_sch",
        repo="UnexpectedMaker/esp32s3",
        path="kicad/NanoS3 Carrier/NanoS3_Carrier.kicad_sch",
        domain="mcu",
        description="Unexpected Maker: NanoS3 ESP32-S3 carrier board",
        license_fallback="MIT",
    ),
    GitHubSpec(
        id="muvox_dc_protection",
        subdir="reference_boards",
        filename="muvox_dc_protection.kicad_sch",
        repo="muvox-io/muVox",
        path="DC_protection.kicad_sch",
        domain="analog_audio",
        description="muVox: speaker DC fault detection & relay protection circuit",
        license_fallback="CC-BY-SA-4.0",
    ),
    GitHubSpec(
        id="leodj_usbc_pd_dcdc",
        subdir="reference_boards",
        filename="leodj_usbc_pd_dcdc.kicad_sch",
        repo="LeoDJ/USB-C_PD_PSU",
        path="Hardware/DCDC.kicad_sch",
        domain="power",
        description="LeoDJ USB-C PD PSU: 240W bidirectional buck-boost DC-DC converter",
        license_fallback="CERN-OHL-S-2.0",
    ),
    GitHubSpec(
        id="open_can_stm32",
        subdir="reference_boards",
        filename="open_can_stm32.kicad_sch",
        repo="ilicmiljan/open-can-controller",
        path="hardware/stm32/StandardModuleV2.kicad_sch",
        domain="mcu",
        description="Open CAN Controller: STM32F072 + TCAN3414 + USB-C",
    ),
]


def find_local_kicad_demos_dir() -> Optional[Path]:
    """Locate KiCad's installed demos directory on the local machine."""
    candidates = [
        Path("/usr/share/kicad/demos"),
        Path("/usr/local/share/kicad/demos"),
    ]
    kicad_cli = shutil.which("kicad-cli")
    if kicad_cli:
        resolved = Path(kicad_cli).resolve()
        # e.g., /nix/store/...-kicad-base-.../bin/kicad-cli -> ../share/kicad/demos
        for parent in resolved.parents:
            demo_dir = parent / "share" / "kicad" / "demos"
            if demo_dir.is_dir():
                candidates.insert(0, demo_dir)
    # Also scan /nix/store if on NixOS
    nix_store = Path("/nix/store")
    if nix_store.is_dir():
        for p in sorted(nix_store.glob("*-kicad-base-*/share/kicad/demos"), reverse=True):
            if p.is_dir():
                candidates.append(p)
    for c in candidates:
        if c.is_dir():
            return c
    return None


def resolve_repo_meta(repo: str) -> Dict[str, str]:
    """Fetch default branch, latest commit SHA, stars, and license via gh api."""
    p = subprocess.run(
        ["gh", "api", f"repos/{repo}"],
        capture_output=True,
        text=True,
        check=True,
    )
    info = json.loads(p.stdout)
    branch = info["default_branch"]
    lic = (info.get("license") or {}).get("spdx_id") or ""
    if lic in ("", "NONE", "NOASSERTION"):
        lic = ""
    cp = subprocess.run(
        ["gh", "api", f"repos/{repo}/commits/{branch}", "--jq", ".sha"],
        capture_output=True,
        text=True,
        check=True,
    )
    sha = cp.stdout.strip()
    return {
        "branch": branch,
        "sha": sha,
        "stars": info.get("stargazers_count", 0),
        "license": lic,
        "html_url": info.get("html_url", f"https://github.com/{repo}"),
    }


def download_github_file(repo: str, sha: str, path: str, dest: Path) -> None:
    """Download a raw file from GitHub pinned to a specific commit SHA."""
    encoded_path = "/".join(urllib.parse.quote(seg, safe="") for seg in path.split("/"))
    url = f"https://raw.githubusercontent.com/{repo}/{sha}/{encoded_path}"
    req = urllib.request.Request(url, headers={"User-Agent": "circuit-synth-corpus-fetcher/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = resp.read()
    text_head = data[:64].decode("utf-8", errors="ignore").lstrip()
    if not text_head.startswith("(kicad_sch"):
        raise ValueError(f"Downloaded file {repo}/{path} is not a modern .kicad_sch (starts with {text_head[:30]!r})")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


def main() -> None:
    SCHEMATICS_DIR.mkdir(parents=True, exist_ok=True)
    demos_dir = find_local_kicad_demos_dir()
    print(f"Local KiCad demos dir: {demos_dir}")

    entries: List[dict] = []
    failures: List[dict] = []

    # 1. Copy local KiCad official demos
    for spec in LOCAL_KICAD_DEMOS:
        dest = SCHEMATICS_DIR / spec.subdir / spec.filename
        if demos_dir is None or not (demos_dir / spec.demo_relpath).is_file():
            failures.append({"id": spec.id, "error": f"Demo not found: {spec.demo_relpath}"})
            print(f"[FAIL] {spec.id}: demo not found")
            continue
        src = demos_dir / spec.demo_relpath
        content_head = src.read_text(encoding="utf-8", errors="ignore")[:64].lstrip()
        if not content_head.startswith("(kicad_sch"):
            failures.append({"id": spec.id, "error": "Not a modern .kicad_sch"})
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        entries.append(
            {
                "id": spec.id,
                "local_path": str(dest.relative_to(CORPUS_DIR)),
                "source_type": "kicad_official_demo",
                "source_org": "KiCad Official Demos (v10.0.4)",
                "upstream_url": spec.upstream_url,
                "upstream_path": spec.demo_relpath,
                "commit_sha": "kicad-10.0.4",
                "license": spec.license,
                "domain": spec.domain,
                "description": spec.description,
                "size_bytes": dest.stat().st_size,
            }
        )
        print(f"[OK]   {spec.id:35s} ({dest.stat().st_size // 1024:>4d} KB)")

    # 2. Download GitHub schematics pinned to commit SHAs
    repo_cache: Dict[str, Dict[str, str]] = {}
    for spec in GITHUB_SPECS:
        dest = SCHEMATICS_DIR / spec.subdir / spec.filename
        try:
            if spec.repo not in repo_cache:
                repo_cache[spec.repo] = resolve_repo_meta(spec.repo)
            meta = repo_cache[spec.repo]
            download_github_file(spec.repo, meta["sha"], spec.path, dest)
            lic = meta["license"] or spec.license_fallback
            entries.append(
                {
                    "id": spec.id,
                    "local_path": str(dest.relative_to(CORPUS_DIR)),
                    "source_type": "github",
                    "source_org": spec.repo.split("/")[0],
                    "repo": spec.repo,
                    "upstream_url": f"https://github.com/{spec.repo}/blob/{meta['sha']}/{urllib.parse.quote(spec.path)}",
                    "upstream_path": spec.path,
                    "commit_sha": meta["sha"],
                    "repo_stars": meta["stars"],
                    "license": lic,
                    "domain": spec.domain,
                    "description": spec.description,
                    "size_bytes": dest.stat().st_size,
                }
            )
            print(f"[OK]   {spec.id:35s} ({dest.stat().st_size // 1024:>4d} KB) @ {meta['sha'][:8]}")
        except Exception as exc:
            failures.append({"id": spec.id, "repo": spec.repo, "path": spec.path, "error": str(exc)})
            print(f"[FAIL] {spec.id}: {exc}")

    manifest_path = CORPUS_DIR / "manifest.raw.json"
    manifest_path.write_text(
        json.dumps(
            {
                "corpus_name": "circuit-synth Human KiCad Schematic Corpus (raw candidates)",
                "total_downloaded": len(entries),
                "total_failed": len(failures),
                "entries": entries,
                "failures": failures,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"\nDone: {len(entries)} downloaded, {len(failures)} failed -> {manifest_path}")


if __name__ == "__main__":
    main()
