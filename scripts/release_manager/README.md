# CCPC release manager — offline contract prototype

First non-mutating component of the approved design. Run only against regular local files in a trusted review workspace, without sudo:

```bash
cd scripts/release_manager
python3 -B -m unittest -v test_manifest
python3 -B manifest.py MANIFEST.json --manifest-sha256 TRUSTED_SHA256 --predecessor-sha256 TRUSTED_PREDECESSOR_SHA256
```

The expected hashes must come from independently trusted records, not the untrusted manifest. Schema 1 is a conservative prototype: exact fields, SHA-256 byte binding, immutable source/image identity shapes, approved site, class/migration flag coherence, required evidence declarations bound to image config and CCPC commit. All eight evidence categories are mandatory. A PASS validates the contract only, not the truth of declarations, actual image, authenticity of evidence, compatibility, active predecessor, recovery or permission to deploy. Evidence verification and full source/recipe/overlay binding, active target manifest, archive verifier, approved scope and runtime adapters remain to be implemented. No Docker/network/DB/service calls or production mutation. Do not pass arbitrary device/FIFO paths. No live manifest or fake production PASS fixture is supplied. Synthetic fixture only.

Exact GitHub blob copies manifest.py 2661124bda4298bcf45166f01fddf838bfc59130 and test_manifest.py 3e9a1d2b4a351c19a868101b48f505967177ead9 verified using git hash-object in isolated assistant scratch workspace; Python unittest 12/12 PASS on 2026-12-03. Not CI, DEVELOPMENT or PRODUCTION runtime testing. No merge or installation authorized. Next refine evidence/manifest contract and verify active backup and recovery foundations before any privileged adapters.
