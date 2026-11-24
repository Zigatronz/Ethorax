from __future__ import annotations

import json

from internal.hasher import ORIENTATION_LABELS


class BKTree:
    def __init__(self, distance_func):
        self.distance_func = distance_func
        self.tree = None

    def add(self, node):
        if self.tree is None:
            self.tree = (node, {})
            return

        current_node, children = self.tree
        while True:
            dist = self.distance_func(node, current_node)
            if dist == 0:
                return
            if dist in children:
                current_node, children = children[dist]
            else:
                children[dist] = (node, {})
                break

    def search(self, target_node, max_distance):
        if self.tree is None:
            return []

        results = []
        candidates = [self.tree]

        while candidates:
            current_node, children = candidates.pop()
            dist = self.distance_func(target_node, current_node)

            if dist <= max_distance:
                results.append((current_node, dist))

            low = dist - max_distance
            high = dist + max_distance

            for child_dist, child_tree in children.items():
                if low <= child_dist <= high:
                    candidates.append(child_tree)

        return results


def hamming_distance(hash_str1, hash_str2):
    h1 = int(hash_str1, 16)
    h2 = int(hash_str2, 16)
    return (h1 ^ h2).bit_count()


def _extract_orientation_hashes(rec):
    raw = rec.get("dhashes")
    base = rec.get("dhash")
    if isinstance(raw, (list, tuple)) and len(raw) > 0:
        return [str(h) for h in raw if h]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list) and len(parsed) > 0:
                return [str(h) for h in parsed if h]
        except Exception as exc:
            _ = exc
    return [base] if base else []


def _record_size_key(rec):
    area = int(rec.get("width") or 0) * int(rec.get("height") or 0)
    fsize = int(rec.get("file_size") or 0)
    return (area, fsize)


def _order_pair_larger_left(rec_a, rec_b):
    """Places the larger image (pixel area, then file size) on the left (path_a)."""
    size_a = _record_size_key(rec_a)
    size_b = _record_size_key(rec_b)
    if size_a > size_b:
        return rec_a["file_path"], rec_b["file_path"]
    if size_b > size_a:
        return rec_b["file_path"], rec_a["file_path"]
    pa, pb = rec_a["file_path"], rec_b["file_path"]
    return (pa, pb) if pa < pb else (pb, pa)


def find_pairs_optimized(records, similarity_threshold=0.85):
    """
    O(N log N) orientation-aware similarity matcher using dhash-bucketed BK-Tree lookups.
    Indexes all 8 dihedral orientation hashes (0/90/180/270 deg + H/V flips) per image,
    searches base hashes against the BK-Tree, and keeps the closest orientation match per pair.
    """
    max_bit_distance = int(round((1.0 - similarity_threshold) * 64, 0))

    base_buckets = {}
    orient_buckets = {}
    tree = BKTree(hamming_distance)

    for rec in records:
        base_hash = rec.get("dhash")
        if not base_hash:
            continue
        base_buckets.setdefault(base_hash, []).append(rec)

        all_hashes = _extract_orientation_hashes(rec)
        # Keep the earliest (lowest orient_idx) occurrence per hash on the same record
        # so orientation 0 ("Original") always wins ties.
        seen_for_rec = set()
        for orient_idx, h in enumerate(all_hashes):
            if not h or h in seen_for_rec:
                continue
            seen_for_rec.add(h)
            bucket = orient_buckets.get(h)
            if bucket is None:
                orient_buckets[h] = [(rec, orient_idx)]
                tree.add(h)
            else:
                bucket.append((rec, orient_idx))

    best_pairs = {}

    for hash_a, bucket_a in base_buckets.items():
        matches = tree.search(hash_a, max_bit_distance)
        for matched_hash, dist in matches:
            bucket_b = orient_buckets.get(matched_hash)
            if not bucket_b:
                continue

            sim_percent = int(((64 - dist) / 64) * 100)
            for rec_a in bucket_a:
                path_a = rec_a["file_path"]
                for rec_b, orient_idx in bucket_b:
                    path_b = rec_b["file_path"]
                    if path_a == path_b:
                        continue

                    combo_key = (path_a, path_b) if path_a < path_b else (path_b, path_a)
                    first, second = _order_pair_larger_left(rec_a, rec_b)
                    label = (
                        ORIENTATION_LABELS[orient_idx]
                        if 0 <= orient_idx < len(ORIENTATION_LABELS)
                        else ""
                    )

                    prev = best_pairs.get(combo_key)
                    # Prefer lower Hamming distance; on tie prefer orientation 0 (Original)
                    score_key = (dist, orient_idx)
                    if prev is None or score_key < prev["_score_key"]:
                        best_pairs[combo_key] = {
                            "pair_key": f"{first}||{second}",
                            "similarity": sim_percent,
                            "hamming_distance": dist,
                            "path_a": first,
                            "path_b": second,
                            "orientation_idx": orient_idx,
                            "orientation_label": label,
                            "_score_key": score_key,
                        }

    match_pairs = []
    for item in best_pairs.values():
        item.pop("_score_key", None)
        match_pairs.append(item)

    match_pairs.sort(key=lambda x: (-x["similarity"], x["hamming_distance"], x["pair_key"]))
    return match_pairs


def find_pairs_legacy(records, similarity_threshold=0.85):
    """
    Mirrors the original unoptimized O(N^2) loop (with orientation hashes) for benchmarking.
    """
    max_bit_distance = int(round((1.0 - similarity_threshold) * 64, 0))
    tree = BKTree(hamming_distance)
    rec_orientations = []
    for r in records:
        hashes = _extract_orientation_hashes(r)
        rec_orientations.append((r, hashes))
        for h in hashes:
            tree.add(h)

    best_pairs = {}
    for r in records:
        path_a = r["file_path"]
        hash_a = r["dhash"]
        matches = tree.search(hash_a, max_bit_distance)
        for matched_hash, dist in matches:
            for match_record, m_hashes in rec_orientations:
                for orient_idx, mh in enumerate(m_hashes):
                    if mh == matched_hash:
                        path_b = match_record["file_path"]
                        if path_a == path_b:
                            continue
                        combo_key = (path_a, path_b) if path_a < path_b else (path_b, path_a)
                        first, second = _order_pair_larger_left(r, match_record)
                        sim_percent = int(((64 - dist) / 64) * 100)
                        label = (
                            ORIENTATION_LABELS[orient_idx]
                            if 0 <= orient_idx < len(ORIENTATION_LABELS)
                            else ""
                        )
                        score_key = (dist, orient_idx)
                        prev = best_pairs.get(combo_key)
                        if prev is None or score_key < prev["_score_key"]:
                            best_pairs[combo_key] = {
                                "pair_key": f"{first}||{second}",
                                "similarity": sim_percent,
                                "hamming_distance": dist,
                                "path_a": first,
                                "path_b": second,
                                "orientation_idx": orient_idx,
                                "orientation_label": label,
                                "_score_key": score_key,
                            }
                        break

    match_pairs = []
    for item in best_pairs.values():
        item.pop("_score_key", None)
        match_pairs.append(item)

    match_pairs.sort(key=lambda x: (-x["similarity"], x["hamming_distance"], x["pair_key"]))
    return match_pairs
