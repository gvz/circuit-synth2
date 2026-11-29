# Human-Designed KiCad Schematic Reference Corpus

A curated corpus of **50 verified, native KiCad (`.kicad_sch`) schematics** authored by experienced open-source hardware teams, built to calibrate and validate `circuit-synth`'s schematic readability & reviewability evaluator (`src/circuit_synth/quality_assurance/schematic_eval`).

Every sheet in this corpus:
- Uses modern KiCad S-expression format (KiCad 6–10, with embedded `lib_symbols`).
- Renders cleanly through `kicad-cli sch export svg --pages 1` (`50 / 50` verified).
- Parses and evaluates cleanly in `schematic_eval` (`>= 10` components per sheet; cluttered or stub outliers filtered out during curation).
- Is pinned to an exact upstream GitHub commit SHA or KiCad 10.0.4 release in [`manifest.json`](manifest.json).

## Corpus Composition

### By Circuit Domain (`50` sheets, `~14 MB`)

| Domain | Sheets | Representative Circuits |
| :--- | :---: | :--- |
| `mcu` | 15 | Nordic nRF54L15, RP2040/RP2350, ESP32-S3, STM32F103/F072, HackRF ARM MCU, SAMD debugger |
| `power` | 12 | nPM1300 PMIC, CERN VME-WREN SMPS, 240W USB-C PD buck-boost, PoE PD, HackRF/Cynthion/Glasgow/STM32H7 multi-rail supplies, solar charger, Bus Pirate programmable current limiter |
| `interface_usb` | 9 | USB-C & ESD protection, ULPI HS-USB PHY, StickHub USB 2.0 hub, RMII Gigabit Ethernet, USB-UART bridges, SWD debugger |
| `analog_audio` | 6 | Op-amp mixer channel strip, ECC83 push-pull tube amp, STM32H7 audio codec, HackRF ADC/DAC, Glasgow precision ADC, speaker DC protection |
| `digital_io` | 6 | CERN clock distribution, Glasgow programmable I/O buffers & level shifters, Bus Pirate 5 I/O buffers, STM32H7 CAN bus, SparkFun peripherals |
| `rf_sdr` | 2 | HackRF Pro RF front-end switches/LNAs & RF clock synthesizer |

### By Source Organization (`14` independent teams)

| Organization / Source | Sheets | License(s) | Subdirectory |
| :--- | :---: | :--- | :--- |
| KiCad Official Demos (v10.0.4, incl. CERN VME-WREN) | 10 | CC-BY-SA-4.0 / CERN-OHL-S-2.0 / Apache-2.0 | `schematics/kicad_demos/` |
| Great Scott Gadgets (`hackrf-pro`, `cynthion-hardware`) | 10 | CERN-OHL-P-2.0 | `schematics/greatscottgadgets/` |
| SparkFun (`SparkFun_IoT_RedBoard-RP2350`, `Thing_Plus_ESP32-S3`, `XRP_Controller`) | 6 | CC-BY-SA-4.0 | `schematics/sparkfun/` |
| Glasgow Interface Explorer (`GlasgowEmbedded/glasgow` revD1) | 5 | 0BSD | `schematics/glasgow/` |
| Antmicro (`stm32h7-hdmi-board`) | 5 | Apache-2.0 | `schematics/antmicro/` |
| Dangerous Prototypes (`BusPirate5-hardware` Rev10A) | 3 | MIT | `schematics/buspirate5/` |
| Easyduino (`Hanqaqa/Easyduino` ESP32-S3 / RP2040 / STM32F103) | 3 | CERN-OHL-P-2.0 | `schematics/reference_boards/` |
| Olimex (`POEv3`, `USB-SERIAL-L`) | 2 | GPL-3.0 | `schematics/olimex/` |
| CIRCUITSTATE, Janelia Research, Unexpected Maker, muVox, LeoDJ, Open CAN | 6 | MIT / BSD-3-Clause / CC-BY-SA-4.0 / CERN-OHL-S-2.0 / GPL-3.0 | `schematics/reference_boards/` |

See [`manifest.json`](manifest.json) for exact per-file URLs, commit SHAs, licenses, and audit metrics.

## Empirical Human Corpus Feature Bands (`n = 50`)

Computed via `uv run python benchmarks/human_kicad_corpus/audit_corpus.py` (`kicad-cli 10.0.4` SVG geometry):

| Feature | P15 | Median | P85 | Std Dev |
| :--- | :---: | :---: | :---: | :---: |
| `wire_vs_label_ratio` | 0.4054 | 0.8766 | 1.0000 | 0.2631 |
| `crossings_per_net` | 0.0000 | 0.0789 | 0.4444 | 0.2250 |
| `mean_bends_per_net` | 0.2105 | 0.6957 | 1.3529 | 0.6180 |
| `wire_mst_ratio` | 1.1999 | 1.3436 | 1.6248 | 0.2165 |
| `passive_orientation_score` | 0.6667 | 0.8301 | 0.9167 | 0.1666 |
| `normalized_net_span` | 0.0231 | 0.0722 | 0.2776 | 0.1342 |
| `pin_collinearity_ratio` | 0.5000 | 0.6165 | 0.7294 | 0.1162 |
| `component_alignment_score` | 0.6857 | 0.8508 | 0.9552 | 0.1163 |
| `bbox_fill_ratio` | 0.0332 | 0.0822 | 0.1326 | 0.0561 |
| `occupied_envelope_ratio` | 0.4123 | 0.7649 | 0.8995 | 0.2210 |

## Reproducing or Re-Auditing

```bash
# Re-download all 50 curated schematics from KiCad demos + GitHub
python3 benchmarks/human_kicad_corpus/fetch_corpus.py

# Re-run kicad-cli SVG export + schematic_eval across the corpus and regenerate manifest.json
uv run python benchmarks/human_kicad_corpus/audit_corpus.py
```
