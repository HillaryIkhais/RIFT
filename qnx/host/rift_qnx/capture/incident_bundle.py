"""Frozen QNX incident bundle assembly.

A frozen incident contains the target manifest, the raw trace, the normalized
trace, the measured results, the diagnosis, and a manifest hash over all
artifact hashes. The original raw .kev trace is always retained; the
normalized output is an additional representation, not a replacement.

The seal is computed over the bytes that are actually on disk, so re-opening
a bundle and re-computing the hash is meaningful: a tampered artifact, a
tampered measurement or a tampered diagnosis all break the seal.

Replay and verification refuse to run if required files are missing or if the
integrity check fails.
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
from typing import Any, Dict, List, Optional

from ..adapters.traceprinter import parse_traceprinter, TraceprinterParseError
from .target_manifest import TargetManifest


RAW_TRACE_NAME = "trace.kev"
NORMALIZED_TRACE_NAME = "trace.traceprinter.txt"
MANIFEST_NAME = "manifest.json"
MEASURED_NAME = "measured_results.json"
DIAGNOSIS_NAME = "diagnosis.json"
SEAL_NAME = "seal.json"


def _sha_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _json_native(value: Any) -> Any:
    """Round-trip a value through JSON so what is hashed is what is stored."""
    return json.loads(json.dumps(value, sort_keys=True, default=str))


class IncidentBundle:
    """A frozen QNX incident, on disk under an incident directory."""

    def __init__(
        self,
        incident_id: str,
        bundle_dir: str,
        raw_trace_name: str = RAW_TRACE_NAME,
    ):
        self.incident_id = incident_id
        self.bundle_dir = bundle_dir
        self.raw_trace_name = raw_trace_name
        self.raw_trace_format = "kev" if raw_trace_name.endswith(".kev") else "text"
        self.manifest: Optional[TargetManifest] = None
        self.trace_raw_path: Optional[str] = None
        self.trace_normalized_path: Optional[str] = None
        self.measured_results: Dict[str, Any] = {}
        self.diagnosis: Dict[str, Any] = {}
        self.manifest_hash: Optional[str] = None
        self.created_at: Optional[str] = None

    # ---- paths ----
    def _path(self, name: str) -> str:
        return os.path.join(self.bundle_dir, name)

    def manifest_path(self) -> str:
        return self._path(MANIFEST_NAME)

    @property
    def required_artifacts(self) -> List[str]:
        return [MANIFEST_NAME, self.raw_trace_name]

    # ---- assembly ----
    def set_manifest(self, manifest: TargetManifest) -> None:
        self.manifest = manifest

    def add_trace_raw(
        self, src_path: str, name: Optional[str] = None,
        fmt: Optional[str] = None,
    ) -> str:
        """Copy the raw trace into the bundle and record its name.

        `name` defaults to "trace.kev". When the source is a traceprinter
        text file rather than a kernel event file, a different name and the
        format "text" are recorded so the bundle never claims to hold a
        .kev file it does not hold.
        """
        os.makedirs(self.bundle_dir, exist_ok=True)
        if name:
            self.raw_trace_name = name
        self.raw_trace_format = fmt or (
            "kev" if self.raw_trace_name.endswith(".kev") else "text"
        )
        dst = self._path(self.raw_trace_name)
        shutil.copyfile(src_path, dst)
        self.trace_raw_path = dst
        return dst

    def add_trace_normalized(self, traceprinter_text: str, src_label: str = "") -> str:
        """Write normalized traceprinter output into the bundle."""
        os.makedirs(self.bundle_dir, exist_ok=True)
        dst = self._path(NORMALIZED_TRACE_NAME)
        with open(dst, "w") as fh:
            fh.write(traceprinter_text)
        self.trace_normalized_path = dst
        return dst

    def parse_normalized_trace(self) -> Any:
        """Parse the bundled normalized trace (returns NormalizedTrace)."""
        if not self.trace_normalized_path or not os.path.exists(self.trace_normalized_path):
            raise FileNotFoundError("normalized trace not present in bundle")
        with open(self.trace_normalized_path) as fh:
            text = fh.read()
        return parse_traceprinter(text, source_file=self.trace_normalized_path)

    def set_measured_results(self, results: Dict[str, Any]) -> None:
        self.measured_results = _json_native(dict(results))

    def set_diagnosis(self, diagnosis: Dict[str, Any]) -> None:
        self.diagnosis = _json_native(dict(diagnosis))

    # ---- sealing ----
    def _artifact_hashes(self) -> Dict[str, str]:
        names = [self.raw_trace_name, NORMALIZED_TRACE_NAME, MANIFEST_NAME]
        return {
            name: (_sha_file(self._path(name)) if os.path.exists(self._path(name)) else "")
            for name in names
        }

    def _read_json(self, name: str) -> Dict[str, Any]:
        path = self._path(name)
        if not os.path.exists(path):
            return {}
        with open(path) as fh:
            try:
                return json.load(fh)
            except json.JSONDecodeError:
                return {}

    def _seal_payload(self, created_at: Optional[str]) -> Dict[str, Any]:
        """The exact structure the manifest hash is computed over.

        Everything is read back from disk so the seal always describes the
        bytes that are actually stored.
        """
        return {
            "incident_id": self.incident_id,
            "created_at": created_at,
            "manifest": self._read_json(MANIFEST_NAME),
            "artifacts": self._artifact_hashes(),
            "measured_results": self._read_json(MEASURED_NAME),
            "diagnosis": self._read_json(DIAGNOSIS_NAME),
        }

    def _hash_payload(self, payload: Dict[str, Any]) -> str:
        canon = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canon.encode()).hexdigest()

    def seal(self) -> str:
        """Compute the manifest hash over the artifacts on disk."""
        if self.created_at is None:
            self.created_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        self.manifest_hash = self._hash_payload(self._seal_payload(self.created_at))
        return self.manifest_hash

    def save(self) -> str:
        """Persist the bundle and seal it. Returns the manifest hash."""
        os.makedirs(self.bundle_dir, exist_ok=True)
        self.created_at = datetime.datetime.now(datetime.timezone.utc).isoformat()
        if self.manifest:
            self.manifest.save(self.manifest_path())
        with open(self._path(MEASURED_NAME), "w") as fh:
            json.dump(self.measured_results, fh, indent=2, default=str)
        with open(self._path(DIAGNOSIS_NAME), "w") as fh:
            json.dump(self.diagnosis, fh, indent=2, default=str)
        h = self.seal()
        with open(self._path(SEAL_NAME), "w") as fh:
            json.dump(
                {
                    "incident_id": self.incident_id,
                    "manifest_hash": h,
                    "sealed_at": self.created_at,
                    "raw_trace": self.raw_trace_name,
                    "raw_trace_format": self.raw_trace_format,
                },
                fh,
                indent=2,
            )
        return h

    # ---- loading ----
    @classmethod
    def load(cls, incident_id: str, bundle_dir: str) -> "IncidentBundle":
        """Re-open a sealed bundle from disk."""
        seal_path = os.path.join(bundle_dir, SEAL_NAME)
        raw_name = RAW_TRACE_NAME
        created_at = None
        stored_hash = None
        if os.path.exists(seal_path):
            with open(seal_path) as fh:
                seal = json.load(fh)
            raw_name = seal.get("raw_trace", RAW_TRACE_NAME)
            created_at = seal.get("sealed_at")
            stored_hash = seal.get("manifest_hash")

        bundle = cls(incident_id, bundle_dir, raw_trace_name=raw_name)
        bundle.created_at = created_at
        bundle.manifest_hash = stored_hash
        manifest_path = bundle.manifest_path()
        if os.path.exists(manifest_path):
            bundle.manifest = TargetManifest.load(manifest_path)
        bundle.measured_results = bundle._read_json(MEASURED_NAME)
        bundle.diagnosis = bundle._read_json(DIAGNOSIS_NAME)
        bundle.trace_raw_path = bundle._path(raw_name)
        bundle.trace_normalized_path = bundle._path(NORMALIZED_TRACE_NAME)
        return bundle

    # ---- integrity verification ----
    def verify_integrity(self) -> List[str]:
        """Return the list of integrity problems (empty list = intact)."""
        problems: List[str] = []
        for name in self.required_artifacts:
            if not os.path.exists(self._path(name)):
                problems.append(f"missing required artifact: {name}")
        if not os.path.exists(self._path(NORMALIZED_TRACE_NAME)):
            problems.append(f"missing required artifact: {NORMALIZED_TRACE_NAME}")
        seal_path = self._path(SEAL_NAME)
        if not os.path.exists(seal_path):
            problems.append("missing seal.json — bundle not sealed")
            return problems

        with open(seal_path) as fh:
            seal = json.load(fh)
        stored = seal.get("manifest_hash")
        created_at = seal.get("sealed_at")

        current = self._hash_payload(self._seal_payload(created_at))
        if stored != current:
            problems.append("manifest hash mismatch — evidence tampered")
        return problems

    def refuse_unless_intact(self) -> None:
        """Raise if the bundle is not intact; replay/verification must not proceed."""
        problems = self.verify_integrity()
        if problems:
            raise ValueError(
                f"Incident {self.incident_id} failed integrity check: " + "; ".join(problems)
            )


def freeze_incident(
    incident_id: str,
    bundle_dir: str,
    manifest: TargetManifest,
    raw_trace_path: str,
    traceprinter_text: str,
    measured_results: Dict[str, Any],
    diagnosis: Dict[str, Any],
    raw_trace_name: Optional[str] = None,
    raw_trace_format: Optional[str] = None,
) -> IncidentBundle:
    """Convenience: assemble, seal, and persist a frozen QNX incident bundle."""
    bundle = IncidentBundle(
        incident_id,
        bundle_dir,
        raw_trace_name=raw_trace_name or RAW_TRACE_NAME,
    )
    bundle.set_manifest(manifest)
    bundle.add_trace_raw(raw_trace_path, name=raw_trace_name, fmt=raw_trace_format)
    bundle.add_trace_normalized(traceprinter_text)
    bundle.set_measured_results(measured_results)
    bundle.set_diagnosis(diagnosis)
    bundle.save()
    return bundle
