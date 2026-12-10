"""All importers, in the order import_all runs them.

Seed sources (Wikidata, Hipo) come first so that country sources (Scorecard, CRICOS) can attach
their programmes to universities that already exist instead of creating duplicates.
To add a source: write a module with an Importer subclass and add it to this list.
"""
from .cricos import CricosImporter
from .hipo import HipoImporter
from .scorecard import ScorecardImporter
from .wikidata import WikidataImporter

IMPORTERS = [WikidataImporter, HipoImporter, ScorecardImporter, CricosImporter]

BY_NAME = {cls.name: cls for cls in IMPORTERS}
