"""Destructive-testing draw plan for the approved recommended kits.

The workshop hands two spare pieces to the destruction lab.  Every piece of one
supply lot must carry the same draw chance, and the sampling design maximises the
hit probability of the hardest-to-reach lot (a maximin design over the lots).
A pair is only drawable when every bag keeps meeting the original readiness
ruler after the pieces leave: at least ``min_kit_pieces`` members and a Ward
cluster root no higher than ``max_ward_distance`` on the frozen scales.  If a lot
can never be hit by any feasible pair, no draw is opened at all.
"""

from itertools import combinations
from random import Random

import numpy as np
from scipy.cluster.hierarchy import linkage
from scipy.optimize import linprog

from .scaling import fit_scales
from .settings import parse_settings
from .ward import build_tree

DRAW_SIZE = 2
PROBABILITY_EPS = 1e-12


class DrawNotPossible(ValueError):
    """No draw may be opened (no feasible pair, or a lot is bound to miss)."""


def ward_height(points: dict[str, tuple[float, ...]]) -> float:
    """Ward root height for a piece subset on the frozen standardized scales.

    SciPy's Ward linkage reproduces the project's greedy builder merge for merge
    when no exact SSE tie occurs.  When the merge sequences ever diverge we fall
    back to the pure-Python reference tree, keeping the deterministic ruler
    authoritative for the readiness check.
    """
    ids = sorted(points)
    link = linkage(np.array([points[piece] for piece in ids]), method='ward')
    reference = build_tree(points)
    reference_sets = [
        tuple(sorted(reference.nodes[merge.node].members))
        for merge in reference.merges
    ]
    clusters = {index: (piece,) for index, piece in enumerate(ids)}
    next_index = len(ids)
    scipy_sets = []
    for row in link:
        left, right = int(row[0]), int(row[1])
        clusters[next_index] = tuple(sorted(clusters[left] + clusters[right]))
        scipy_sets.append(tuple(sorted(clusters[next_index])))
        next_index += 1
    if scipy_sets != reference_sets:
        return reference.nodes[reference.merges[-1].node].height
    return float(link[-1, 2])


def plan_destructive_draw(result: dict, rows: list[dict], settings: dict, seed: int) -> dict:
    """Build the deterministic two-piece destructive draw plan for an approved run.

    ``result`` is the stored analysis output, ``rows`` the imported ledger rows and
    ``seed`` a stable seed (the run id) so retries reproduce the same draw.
    Raises :class:`DrawNotPossible` when the workshop must not start drawing.
    """
    options = parse_settings(settings)
    normalized = {row['id']: row for row in rows}
    pieces, lot_of, points, group_of = _ready_universe(result, normalized, options)
    groups = {}
    for piece, group in group_of.items():
        groups.setdefault(group, []).append(piece)
    groups = {group: sorted(members) for group, members in sorted(groups.items())}
    if len(pieces) < DRAW_SIZE:
        raise DrawNotPossible('获批套件可抽件不足两件，无法开抽。')

    candidates = []
    for first, second in combinations(pieces, DRAW_SIZE):
        touched_groups = {}
        for group, members in groups.items():
            remaining = [piece for piece in members if piece not in (first, second)]
            if len(remaining) < options['min_kit_pieces']:
                touched_groups = None
                break
            if len(remaining) != len(members):
                height = ward_height({piece: points[piece] for piece in remaining})
                if height > options['max_ward_distance']:
                    touched_groups = None
                    break
                touched_groups[group] = {
                    'remaining_pieces': len(remaining),
                    'residual_ward_distance': height,
                }
        if touched_groups is not None:
            candidates.append({'pieces': [first, second], 'touched_groups': touched_groups})

    if not candidates:
        raise DrawNotPossible('没有任何一对料取走后仍能让每袋满足件数与 Ward 距离标尺，本次不开抽。')
    lots = sorted({lot_of[piece] for piece in pieces})
    for lot in lots:
        if not any(lot in (lot_of[pair['pieces'][0]], lot_of[pair['pieces'][1]]) for pair in candidates):
            raise DrawNotPossible(f'批次 {lot} 注定抽不到，按规则本次不开抽。')

    support, min_hit = _maximin_design(candidates, lot_of, lots)
    selected = _sample_pair(support, seed)
    selected_pieces = selected['pieces']
    locked_groups = sorted({group_of[piece] for piece in selected_pieces})
    remaining_pieces = [
        {
            'id': piece,
            'lot_id': lot_of[piece],
            'group_id': group_of[piece],
            'residual_pieces': selected['touched_groups'].get(
                group_of[piece], {}).get('remaining_pieces', len(groups[group_of[piece]])),
            'residual_ward_distance': selected['touched_groups'].get(
                group_of[piece], {}).get('residual_ward_distance'),
            'draw_state': 'released',
        }
        for piece in pieces if piece not in selected_pieces
    ]
    return {
        'draw_size': DRAW_SIZE,
        'seed': seed,
        'recommended_clusters': result['metrics']['建议切树簇数'],
        'eligible_piece_count': len(pieces),
        'lots': lots,
        'feasible_pair_count': len(candidates),
        'min_lot_hit_probability': min_hit,
        'lot_hit_probabilities': {
            lot: sum(
                probability
                for pair, probability in support
                if lot in (lot_of[pair['pieces'][0]], lot_of[pair['pieces'][1]])
            )
            for lot in lots
        },
        'sampling_support': [
            {
                'pieces': pair['pieces'],
                'probability': probability,
                'touched_groups': pair['touched_groups'],
            }
            for pair, probability in support
        ],
        'selected_pieces': selected_pieces,
        'selected_lots': sorted({lot_of[piece] for piece in selected_pieces}),
        'locked_group_ids': locked_groups,
        'residual_groups': selected['touched_groups'],
        'remaining_pieces': remaining_pieces,
        'status': 'drawn',
    }


def _ready_universe(result: dict, normalized: dict, options: dict) -> tuple[
        list[str], dict[str, str], dict[str, tuple[float, ...]], dict[str, str]]:
    """Collect ready pieces of the recommended cut from the stored member table."""
    clusters = result['metrics']['建议切树簇数']
    table = next(table for table in result['tables'] if table['key'] == 'kit_members')
    pieces, lot_of, group_of = [], {}, {}
    for row in table['rows']:
        if row['clusters'] != clusters or row['kit_status'] != 'ready':
            continue
        piece = row['id']
        pieces.append(piece)
        lot_of[piece] = row['lot_id']
        group_of[piece] = row['group_id']
    if len(pieces) < DRAW_SIZE:
        raise DrawNotPossible('获批套件中没有足够的可抽件。')
    points = _frozen_points(normalized, options)
    return sorted(pieces), lot_of, points, group_of


def _frozen_points(normalized: dict, options: dict) -> dict[str, tuple[float, ...]]:
    """Reapply the frozen historical scales to rebuild standardized coordinates."""
    from .records import size_screen

    pending = [row for row in normalized.values() if row['split'] == 'pending']
    eligible, _ = size_screen(pending, options)
    reference = [row for row in normalized.values() if row['split'] == 'train']
    scales = fit_scales(reference, options['tone_weight'])
    return {row['id']: tuple(scale.apply(row) for scale in scales) for row in eligible}


def _maximin_design(candidates: list[dict], lot_of: dict[str, str], lots: list[str]) -> tuple[
        list[tuple[dict, float]], float]:
    """Solve the maximin LP over pair probabilities.

    Variables are one probability per feasible pair plus ``t``; each lot gets a
    ``t - hit(lot) <= 0`` row and the probabilities sum to one.  The objective
    maximises ``t``, the weakest lot's hit probability.  Pair support and equal
    within-lot marginals follow from the feasible-pair universe and the LP.
    """
    count = len(candidates)
    lot_rows, lot_rhs = [], []
    for lot in lots:
        row = [
            -1.0 if lot in (lot_of[pair['pieces'][0]], lot_of[pair['pieces'][1]]) else 0.0
            for pair in candidates
        ]
        row.append(1.0)
        lot_rows.append(row)
        lot_rhs.append(0.0)
    solution = linprog(
        c=[0.0] * count + [-1.0],
        A_ub=np.array(lot_rows), b_ub=np.array(lot_rhs),
        A_eq=np.array([[1.0] * count + [0.0]]), b_eq=np.array([1.0]),
        bounds=[(0.0, None)] * count + [(0.0, 1.0)],
        method='highs',
    )
    if not solution.success:
        raise DrawNotPossible('最大最小批次命中概率的抽样设计无解，本次不开抽。')
    probabilities = solution.x[:-1]
    min_hit = float(solution.x[-1])
    support = [
        (candidates[index], float(probabilities[index]))
        for index in range(count)
        if probabilities[index] > PROBABILITY_EPS
    ]
    total = sum(probability for _, probability in support)
    support = [(pair, probability / total) for pair, probability in support]
    return support, min_hit


def _sample_pair(support: list[tuple[dict, float]], seed: int) -> dict:
    """One deterministic draw; retries reuse the stored plan instead of resampling."""
    rng = Random(seed)
    threshold = rng.random()
    cumulative = 0.0
    for pair, probability in support:
        cumulative += probability
        if threshold <= cumulative:
            return pair
    return support[-1][0]
