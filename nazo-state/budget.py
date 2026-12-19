"""Calculate scheduled compact windows in seconds, excluding variable overhead."""
import argparse
import json
from math import ceil

from acceptance.accept import rows_for
from suite import COMPACT_SETTLE, COMPACT_WARMUP, order, suite


def budget(engines, rounds=None, repetitions=5):
    if engines < 2 or repetitions < 5:
        raise ValueError('need >=2 TCP engines and >=5 embedded repetitions')
    arms = engines + 1
    block = arms * (2 if arms % 2 else 1)
    if rounds is None:
        rounds = ceil(6 / block) * block
    order(list(range(arms)), rounds, 0)
    tcp = rounds * sum(c['seconds'] + COMPACT_WARMUP + COMPACT_SETTLE
                       for c in suite('compact'))
    tcp = round(tcp, 3)
    rows = [r for r in rows_for('compact', repetitions) if r['engine'] == 'nazo']
    embedded = sum(r['seconds'] + r['warmup'] for r in rows)
    return dict(embedded_cases=len(rows) // (2 * repetitions),
                tcp_cases=len(suite('compact')),
                embedded_processes_per_engine=len(rows),
                tcp_windows_per_arm=len(suite('compact')) * rounds,
                tcp_rounds=rounds, embedded_repetitions=repetitions,
                embedded_per_engine_s=embedded, tcp_per_arm_s=tcp,
                both_layers_one_engine_s=embedded + tcp,
                extra_AA_s=tcp, all_serial_s=2 * embedded + arms * tcp,
                remaining_before_30min_per_dual_engine_s=round(1800 - embedded - tcp, 3))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engines', type=int, required=True, help='TCP engines excluding AA')
    parser.add_argument('--rounds', type=int)
    parser.add_argument('--repetitions', type=int, default=5)
    print(json.dumps(budget(**vars(parser.parse_args())), indent=2))
