# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Compatibility entry point for the DOCX spike's OOXML candidate."""

from .._ooxml import FAMILIES, NAMESPACES, parse_ooxml


__all__ = ['FAMILIES', 'NAMESPACES', 'parse_ooxml']
