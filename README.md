# J533_PQ

A small tool that adds CAN routes to the VW Group **PQ** gateway (J533, part number `7N0 907 530`). You give it
**your own** stock flash file (SGO) and the routes you want. It writes a new SGO that you flash with your tester.

Version 1 does one thing: **1:1 forwards**. The gateway receives a frame on one bus and sends it unchanged, with
the same ID, on one or more other buses. Other changes (new IDs, translations, code changes) can come later.

The route files in [`routes/`](routes) are for the companion releases:

| Route file | For | What it does | Tested |
|---|---|---|---|
| `soundaktor-a9` | [Soundaktor_PQ](https://github.com/MIGINC/Soundaktor_PQ) | Tester on the OBD port reaches the Soundaktor (A9) | On a bench gateway (1708, flashed with ODIS) |
| `rdk-mib2` | [Druck_RE](https://github.com/MIGINC/Druck_RE) `-mib2` recipes | The tyre pressure module's BAP answers `0x6DD` also go to the head unit | **Not tested** (emulator only, as part of a larger image) |

This repo contains no VW files. You supply the SGO. The `route` command refuses a file that is not the stock SGO.

## Terms

- **J533, gateway**: the module that connects the CAN buses of the car and the OBD port. Diagnostic address 19.
- **SGO**: the VW flash file for one part number and software version.
- **Stock SGO**: the unchanged VW SGO.
- **Forward**: the gateway sends a received frame unchanged, with the same ID, on other buses.
- **Route**: one instruction such as `Diag:71C=ACAN`. In version 1, each route makes, extends or removes a forward.
- **BAP**: the protocol between the cluster, the head unit and other modules. The gateway forwards BAP frames. It does not read them.
- **Route byte**: for each bus and each 11-bit ID, the gateway has one byte that says what it does with the frame.
- **Flash CRC**: a checksum that the gateway calculates over its own flash. The tool corrects it.
- **Emulator**: a software model of the gateway's microcontroller that runs the real firmware with simulated CAN input.

## The buses

The tool uses the names in the first column. It also accepts the German name in brackets.

| Name | Bus | Speed |
|---|---|---|
| `ACAN` (`Antrieb`) | Drivetrain CAN | 500 kbit/s |
| `Cluster` (`Kombi`) | The CAN bus to the instrument cluster only | 500 kbit/s |
| `ICAN` (`Infotainment`) | Infotainment CAN | 100 kbit/s |
| `KCAN` (`Komfort`) | Convenience CAN | 100 kbit/s |
| `Diag` (`Diagnose`) | The OBD port | 500 kbit/s |
| `ECAN` (`Extended`) | Extended CAN (for example ACC, lane change assist, camera) | 500 kbit/s |

## The SGO you need

These files are supported:

| File | SW | sha256 | Tested |
|---|---|---|---|
| `7N0907530BR_1708.sgo` | 1708 | `41999e43d097e1a39a05df69356ef6af45e544b319837a03c2eb502b1ba677ef` | On a bench gateway (soundaktor-a9) |
| `7N0907530BL_1682.sgo` | 1682 | `585c6e9e75fe6fa7dbc0432f615eec2d757c366b6afc1d89c9b33f951d401ffb` | **Not tested** on a gateway |

Make sure that your tester accepts the file for your gateway before you patch it.

For 1682, the list of IDs that the gateway sends itself was read from the firmware with
[`tools/gateway_tx.py`](tools/gateway_tx.py). For the messages that the gateway builds from signals, the tool does not
yet know the bus, so it treats each of these IDs as sent on every bus. On 1682 the tool therefore refuses some routes
that it accepts on 1708. It never accepts a route that it refuses on 1708. Read [`docs/routing.md`](docs/routing.md).

## Usage

The tool needs Python 3.8 or newer. You do not need to install other packages.

```
python j533_patcher.py list
python j533_patcher.py check 7N0907530BR_1708.sgo
python j533_patcher.py show  7N0907530BR_1708.sgo 71C,786
python j533_patcher.py route 7N0907530BR_1708.sgo @routes/soundaktor-a9.routes
python j533_patcher.py route 7N0907530BR_1708.sgo Diag:71C=ACAN ACAN:786=Diag
python j533_patcher.py diff  7N0907530BR_1708.sgo 7N0907530BR_1708_J533PQ_xxxx.sgo
```

`route` writes `7N0907530BR_1708_J533PQ_xxxx.sgo` in the folder of the input file. `xxxx` is a 4-digit hex code. The
tool calculates it from the changed route bytes, so the same routes always give the same name. Use `-o <file>` to write
a different file. Use `-n` to check the routes and write no file. You can give more than one route file and more routes on the same command line.

### Route syntax

```
BUS:ID=BUS          new forward. The route byte must be FF (the stock gateway drops the ID)
BUS:ID=BUS+BUS      new forward to two buses
BUS:ID+=BUS         add a bus to an existing forward (for example a BAP answer to the head unit)
BUS:ID-=BUS         remove a bus from an existing forward
```

The first bus is where the frame comes from. The ID is hexadecimal, `000` to `7FF`. In a route file, put one or more
routes on each line. Text after `#` is a comment.

### What the tool checks

The tool refuses a route, and writes nothing, if:

- the file is not the stock SGO, or its checksums are wrong;
- the route byte is not FF and not a forward (the gateway uses the ID itself, for its signals, network management or
  TP2.0);
- the ID already exists on the target bus, or the gateway sends its own message with that ID there;
- the target is the bus that the frame comes from.

It warns, but continues, if:

- the target is a 100 kbit/s bus and the source is a 500 kbit/s bus. A message with a short cycle time can overload
  the slow bus;
- another bus already forwards the same ID to the target. This is correct only if the car has one sender of that ID;
- the route removes a forward that VW put in;
- the ID is in the range `300`-`33F` or is `740`. VCDS and ODIS can use these IDs for TP2.0 data channels.

The tool cannot see what other modules send. Before you add a route, make sure that no module on the target bus
sends the same ID. Read [`docs/routing.md`](docs/routing.md).

After it writes the file, the tool reads it back. It checks all checksums and compares the flash image with the stock
SGO. Only the route bytes, the flash CRC word and, with `--tag`, the name can be different. In the SGO, the block
checksums and the file checksum also change. If the result is the same, byte for byte, as a tested file, the tool says
so. Otherwise it prints `UNTESTED`.

### The VCDS name (optional)

The new SGO keeps VW's part number and software version, so VCDS still shows `1708`. With `--tag`, the tool also
changes the name that VCDS shows as "Component" to `J533  GW xxxx`. `xxxx` is the same code as in the file name. You
can then see that a gateway has custom routes. A tagged file never matches a tested file, so the tool always prints
`UNTESTED`. The tag is not tested. The same name format, with a different code, ran in the emulator.

## Flashing

> **WARNING:** A WRONG ROUTE ON THE DRIVETRAIN CAN (ACAN) CAN DISTURB THE ENGINE, BRAKE AND STEERING MODULES. TEST A
> NEW ROUTE ON A GATEWAY ON THE BENCH BEFORE YOU INSTALL IT IN A CAR.

> **CAUTION:** KEEP YOUR STOCK SGO. IF YOU FLASH IT AGAIN, THE GATEWAY GOES BACK TO THE STOCK ROUTES.

Flash the new SGO onto address 19 as a usual gateway update. The tested files were flashed with ODIS. The SGO does not
write the bootloader, so a gateway with a bad application still accepts the stock SGO.

The routes do not need coding. A module that you reach through a new route can also need an entry in the gateway
installation list. Version 1 does not change the installation list.

## Not supported

- Software versions other than 1708 and 1682, and other gateway part numbers (for example `1K0 907 530`).
- 29-bit IDs. The gateway routes only 11-bit IDs.
- Routes that change the ID or the data of a frame.
- Programmer dumps. Use the SGO.

## Disclaimer

These patches are research. There is no warranty, and you flash at your own risk. A wrong route can disturb other
modules on the bus. A defective flash can make the gateway unusable until you flash it again. Make sure that the result
is legal in your country. This project has no connection with Volkswagen AG.

## License

MIT, see [LICENSE](LICENSE). Contributions, logs and corrections are welcome. Open an issue.
