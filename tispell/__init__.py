"""TiSpell v2 — multi-annotator review platform backend.

A "Grammarly for Tibetan": annotators review a weak spell-correction model's
output segment by segment and record the correct answer, which becomes reusable
labeled data.

This package is the bootable walking skeleton (TICKET 01): the empty v2 schema,
the auth / current-user seam, the corrector seam, and a FastAPI app exposing
``GET /api/me``. Later tickets add upload/segmentation, model pre-compute,
pool/claim, segment review, export, docs and the frontend.
"""

__all__ = ["__version__"]

__version__ = "0.2.0"
