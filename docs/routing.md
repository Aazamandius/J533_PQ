# How the gateway forwards frames

This document gives the background for `j533_patcher.py route`: what one route byte does, how the tool finds the
bytes, and what it does not check.

## One byte per bus and ID

The gateway has six receive tables, one for each bus. Each table has 2048 bytes, one for each 11-bit ID. When a frame
comes in, the receive interrupt reads the byte for that bus and ID:

| Byte | Meaning |
|---|---|
| `FF` | Drop the frame |
| `C0`-`FE` | **Forward**: send the frame unchanged, with the same ID, on the buses in the low 6 bits |
| `00`-`3F` | Signal message: the gateway uses the data itself (copies, translations, its own messages) |
| `80` | Network management |
| `81` | TP2.0 channel setup |

The bits of a forward byte:

| Bit | 0 | 1 | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|---|
| Bus | ACAN | Cluster | ICAN | KCAN | Diag | ECAN |

Examples from the stock gateway: the ABS diagnostic request `Diag[713] = C1` (to ACAN), and the response
`ACAN[77D] = D0` (to Diag). The tester on the OBD port and the module can only talk if both directions have a forward.

A forward cannot change the ID or the data. Version 1 changes only forward bytes.

## How the tool finds the tables

The tool does not use fixed addresses. It finds the code of the receive interrupt in the application. This code reads
one far pointer for each bus. The tool follows these pointers. `show` prints the table addresses for your file.

## Checksums

Each route byte is inside the range of the gateway's flash CRC. The gateway calculates a CRC-16/ARC over its flash
and compares it with a stored word. The seed, the address ranges and the stored word are in a small descriptor at the
start of the application. The tool calculates the new value and stores it.

The SGO has two more checksums: a CRC-16/ARC (seed `0x1234`) for each block, which the bootloader checks during the
download, and a byte sum for the whole file. The tool corrects both. All other bytes of the SGO stay the same,
including the identification. VCDS therefore still shows the stock software version.

## What the tool checks, and what it cannot check

The tool knows what the gateway does with each ID on each bus, and which IDs the gateway sends itself. From this it
refuses a route that puts an ID onto a bus where:

- the gateway already receives that ID (so a module on that bus sends it), or
- the gateway already sends a message with that ID.

The tool does **not** know what modules send that the gateway ignores. If a module on the target bus sends the same
ID, and the gateway drops it today, the two senders will collide. Use the CAN matrix of the car or a log of the target
bus to make sure that the ID is free there.

### The gateway's own messages, per software version

`bases.json` lists, for each supported SGO and each bus, the IDs that the gateway sends itself (`gateway_tx`).

For 1682 (`7N0907530BL_1682.sgo`), [`tools/gateway_tx.py`](../tools/gateway_tx.py) reads the list from the firmware.
The gateway sends in two ways:

| Way | Table in 1682 | Bus |
|---|---|---|
| Fixed CAN message objects | IDs at `C0B138`, transmit object indices at `C0A646`, bounds per bus at `C0A464` | Exact |
| Messages that the gateway builds from received signals | `(ID << 2, DLC)` pairs at `C0A250`, ended by `2000` | Not decoded |

The tool does not yet know the bus of each signal message. It puts each of these IDs on every bus. The 1682 list
therefore contains every ID of the 1708 list on the same bus, plus more. With 1682, the tool can refuse a route that
would be safe. It does not accept a route that it refuses with 1708.

The 1682 objects include IDs that are not in the 1708 list, for example `5DC` and `3B2` on ACAN, `6D7` and `677` on
the cluster bus, and `100`, `113`, `150`-`154` on the OBD port. The gateway probably sends some of these only with
some codings, but the tool treats all of them as sent.

### Bus load

`ICAN` and `KCAN` run at 100 kbit/s, the other buses at 500 kbit/s. A message with a short cycle time from a fast bus
can fill a slow bus. Diagnostic and BAP messages do not overload a slow bus, because modules send them only on request
or when a value changes.

### TP2.0 channels

VCDS and ODIS use TP2.0 for the older modules. The gateway sets these channels up at run time. The module and the
tester set the data IDs during the session, so the IDs are in no table. Our measurements found IDs such as `0x300`,
`0x32E` and `0x740`. The tool warns for `300`-`33F` and `740`. A permanent forward of such an ID can disturb a
diagnostic session. UDS (ISO-TP) diagnostics use fixed IDs, so this does not affect them.

### Diagnostic pairs

A UDS module needs two routes: its request ID from `Diag` to its bus, and its response ID from its bus to `Diag`. On PQ
the response is usually the request plus `0x6A` (`713` / `77D`), but use the IDs of your module. The functional
request `0x700` already goes from `Diag` to every bus.

## Writing a route file

```
# title: One line that `list` shows
# status: what was tested, where, and when
#
# Why the route is needed, and which module sends and receives the IDs.
Diag:71C=ACAN     # request
ACAN:786=Diag     # response
```

Test a new route on a gateway on the bench (not in a car) before you install it in a car.
