"""Reusable video analysis: probe, normalize, per-second signals, shots, transcripts, embeddings.

Workstream 2 (ingest, moments) uses these; the virality feature extractor (brief V1) should reuse them
rather than re-implement FFmpeg probing, transcription, shot detection or energy curves.
"""
