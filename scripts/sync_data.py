#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility entrypoint forwarding to standalone 17-source etf_ops.py."""

import sys
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from etf_ops import main

if __name__ == "__main__":
    sys.exit(main())
