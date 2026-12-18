#!/usr/bin/env python3
# -*- coding: utf-8 -*-

# This code is part of the TrinityX software suite
# Copyright (C) 2026  ClusterVision Solutions b.v.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>

"""
Time the fabric plugin against a large fabric read by many at once: HCAs behind leaf
switches of 40 ports, every reader arriving before the first scan has finished. ibnetdiscover,
sysfs and Luna are stood in for; the parser, the naming and the held scan are real.

    python tests/perf/fabric_readers.py [hcas] [readers] [scan seconds]
"""

__author__      = "Giovanni Lunardi"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Giovanni Lunardi"
__email__       = "giovanni.lunardi@clustervision.com"
__status__      = "Development"

import json
import os
import platform
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from trixd.common import settings as configuration  # noqa: E402
from trixd.db import engine as database  # noqa: E402
from trixd.plugins.fabric import backend as fabric  # noqa: E402


def output(hcas: int) -> str:
    """
    ibnetdiscover's output for `hcas` HCAs, 40 to each leaf switch, each link printed from both
    ends as ibnetdiscover prints it.
    """
    lines = []
    for leaf in range(0, hcas, 40):
        switch = f"{0xb8cef60300000000 + leaf:016x}"
        lines += [f'Switch\t41 "S-{switch}"\t\t# "leaf{leaf // 40}" base port 0 lid 1 lmc 0']
        lines += [f'[{port + 1}]\t"H-{0xa0 << 56 | index:016x}"[1]({0xa0 << 56 | index:x}) '
                  f'\t\t# "node{index:04d} mlx5_0" lid 2 4xHDR'
                  for port, index in enumerate(range(leaf, min(leaf + 40, hcas)))]
        lines.append("")
    for index in range(hcas):
        lines += [f'Ca\t1 "H-{0xa0 << 56 | index:016x}"\t\t# "node{index:04d} mlx5_0"',
                  f'[1]({0xa0 << 56 | index:x}) \t"S-{0xb8cef60300000000 + index // 40 * 40:016x}"'
                  f'[{index % 40 + 1}]\t\t# lid 2 lmc 0 "leaf{index // 40}" lid 1 4xHDR', ""]
    return "\n".join(lines)


def main(hcas: int, readers: int, scan: float) -> None:
    """
    Every reader at once against a plugin that has scanned nothing, then one line each.
    """
    scratch = tempfile.mkdtemp(prefix="trixd-perf-")
    try:
        ini = os.path.join(scratch, "trixd.ini")
        with open(ini, "w", encoding="utf-8") as handle:
            handle.write(f"[LOGGER]\nLEVEL = error\nLOGFILE =\n"
                         f"[DATABASE]\nURL = sqlite:///{scratch}/trixd.db\n")
        configuration.set_current(configuration.load(ini))
        database.start(configuration.current().database.url)

        printed, runs, waiting = output(hcas), [], {"now": 0, "peak": 0}
        lock = threading.Lock()

        def run(argv, **kwargs):
            """
            ibnetdiscover taking `scan` seconds.
            """
            runs.append(argv)
            time.sleep(scan)
            return SimpleNamespace(ok=True, code=0, out=printed, err="")

        names = {f"node{index:04d}": {} for index in range(hcas)}
        fabric.shell.run = run
        fabric.luna = lambda: SimpleNamespace(nodes=lambda: names)
        fabric.technology = lambda: ("infiniband", "")
        backend, spent, sizes = fabric.Backend(), [], []

        def read() -> None:
            """
            One reader, counted while it is inside the plugin.
            """
            with lock:
                waiting["now"] += 1
                waiting["peak"] = max(waiting["peak"], waiting["now"])
            started = time.perf_counter()
            answer = backend.topology()
            spent.append(time.perf_counter() - started)
            with lock:
                waiting["now"] -= 1
            sizes.append(len(answer["devices"]))

        threads = [threading.Thread(target=read) for _ in range(readers)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        started = time.perf_counter()
        document = json.dumps(backend.topology())
        held = time.perf_counter() - started

        print(f"{hcas} HCAs, {readers} readers, a scan of {scan} s, "
              f"Python {platform.python_version()} on {platform.node()}")
        print(f"  {'scans started':44} {len(runs):9d}")
        every = hcas + -(-hcas // 40)
        print(f"  {'readers answered with every device':44} "
              f"{sum(size == every for size in sizes):9d}")
        print(f"  {'peak readers inside the plugin at once':44} {waiting['peak']:9d}")
        print(f"  {'slowest reader, scan included':44} {max(spent) * 1000:9.1f} ms")
        print(f"  {'scan to answer, beyond the scan itself':44} "
              f"{(max(spent) - scan) * 1000:9.1f} ms")
        print(f"  {'a reader answered from memory':44} {held * 1000:9.1f} ms")
        print(f"  {'topology document':44} {len(document) / 1024:9.1f} KiB")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 1000,
         int(sys.argv[2]) if len(sys.argv) > 2 else 100,
         float(sys.argv[3]) if len(sys.argv) > 3 else 2.0)
