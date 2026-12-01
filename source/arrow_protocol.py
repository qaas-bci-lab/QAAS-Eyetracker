"""Seeded arrow checks and accepted fixation windows for raw test capture."""
from collections import deque
from copy import deepcopy
import csv
import math
import random
import uuid


DIRECTIONS = ('up', 'down', 'left', 'right')
VERSION = 1
PREVIEW_S = 2.0
ARROW_VISIBLE_S = .3
ARROW_VISIBLE_RANGE_S = (.01, 2.9)
ARROW_LEAD_RANGE_S = (3., 5.)
MIN_FIXATION_S = ARROW_LEAD_RANGE_S[1]


def default_arrow_protocol(scheme_id):
    return dict(version=VERSION, seed=uuid.uuid5(uuid.NAMESPACE_URL, str(scheme_id)).int >> 64,
                layout='5', random_points=9, calibration_points=9, duration_s=60.,
                fixation_min_s=12., fixation_max_s=15., arrow_visible_s=ARROW_VISIBLE_S,
                probe_min=0, probe_max=0)


def _number(value, name, minimum, maximum, *, integer=False):
    if (isinstance(value, bool) or not isinstance(value, (int if integer else (int, float)))
            or not minimum <= value <= maximum):
        raise ValueError(f'{name}必须介于 {minimum:g} 和 {maximum:g} 之间')
    return int(value) if integer else float(value)


def normalize_arrow_protocol(value, scheme_id):
    if not isinstance(value, dict):
        raise ValueError('测试方案格式无效')
    settings = default_arrow_protocol(scheme_id)
    settings.update({name: value[name] for name in settings if name in value})
    if settings['version'] != VERSION:
        raise ValueError('测试方案版本不受支持')
    if settings['layout'] not in ('1', '5', '9', 'random'):
        raise ValueError('请选择 1 点、5 点、9 点或随机点')
    calibration_points = settings['calibration_points']
    if type(calibration_points) is not int or calibration_points not in (5, 9):
        raise ValueError('采集校准为 5 点或 9 点')
    for key, name, lo, hi in (
        ('seed', '随机种子', 0, 2**64 - 1), ('random_points', '随机点数量', 1, 99),
        ('probe_min', '最少箭头次数', 0, 10000), ('probe_max', '最多箭头次数', 0, 10000),
    ):
        settings[key] = _number(settings[key], name, lo, hi, integer=True)
    for key, name, lo, hi in (
        ('duration_s', '有效注视时长', 1, 7200),
        ('fixation_min_s', '最短注视时长', MIN_FIXATION_S, 300),
        ('fixation_max_s', '最长注视时长', MIN_FIXATION_S, 300),
        ('arrow_visible_s', '箭头闪现时长', *ARROW_VISIBLE_RANGE_S),
    ):
        settings[key] = _number(settings[key], name, lo, hi)
    low, high = settings['fixation_min_s'], settings['fixation_max_s']
    if low > high:
        raise ValueError('单点最短注视时长不能大于最长时长')
    bounds = settings['probe_min'], settings['probe_max']
    if any(bounds) and (not 0 < bounds[0] <= bounds[1]
                        or bounds[1] * high + 1e-7 < settings['duration_s']):
        raise ValueError('箭头次数范围无效，或上限次数不足以达到有效注视时长')
    if any(bounds) and bounds[1] < (settings['random_points'] if settings['layout'] == 'random'
                                    else int(settings['layout'])):
        raise ValueError('最多箭头次数至少应覆盖每个注视位置')
    return settings


def migrate_saved_arrow_protocol(value, scheme_id):
    """Adopt new defaults on reload while preserving valid custom settings."""
    if isinstance(value, dict) and 'arrow_visible_s' not in value:
        previous = default_arrow_protocol(scheme_id)
        previous.pop('arrow_visible_s')
        previous.update(fixation_min_s=10., fixation_max_s=14.)
        if value == previous:
            value = dict(value, fixation_min_s=12., fixation_max_s=15.)
        else:
            value = dict(value)
            for key in ('fixation_min_s', 'fixation_max_s'):
                duration = value.get(key)
                if type(duration) in (int, float) and .5 <= duration < MIN_FIXATION_S:
                    value[key] = MIN_FIXATION_S
    return normalize_arrow_protocol(value, scheme_id)


def _positions(settings, rng):
    layout = settings['layout']
    if layout == '1':
        points = [(.5, .5)]
    elif layout == '5':
        points = [(.5, .5), (.15, .15), (.85, .15), (.15, .85), (.85, .85)]
    elif layout == '9':
        points = [(x, y) for y in (.15, .5, .85) for x in (.15, .5, .85)]
    else:
        points = [(rng.uniform(.12, .88), rng.uniform(.12, .88))
                  for _ in range(settings['random_points'])]
    return [dict(point_id=index, x=x, y=y) for index, (x, y) in enumerate(points)]


def arrow_count_range(settings):
    layout = settings['layout']
    positions = settings['random_points'] if layout == 'random' else int(layout)
    duration = settings['duration_s']
    minimum = max(positions, math.ceil(duration / settings['fixation_max_s'] - 1e-10))
    maximum = math.floor(duration / settings['fixation_min_s'] + 1e-10)
    if settings['probe_min']:
        minimum = max(minimum, settings['probe_min'])
        if minimum > settings['probe_max']:
            raise ValueError('箭头次数上限不足以覆盖全部注视位置或达到累计有效时长。')
        maximum = min(maximum, settings['probe_max'])
    # If exact filling is impossible, plan the fewest sufficient trials and
    # trim excess time from the accepted label windows, not from point display.
    return minimum, max(minimum, maximum)


def arrow_plan(settings):
    rng = random.Random(settings['seed'])
    positions = _positions(settings, rng)
    low, high, duration = (settings['fixation_min_s'], settings['fixation_max_s'],
                           settings['duration_s'])
    count_min, count_max = arrow_count_range(settings)
    count = rng.randint(count_min, count_max)
    # Reserve enough for the full valid duration, drawing the remaining slack
    # randomly so each onset stays in the operator's interval.
    remaining = max(duration, count * low)
    timings = []
    for index in range(count):
        lower = min(high, max(low, remaining - (count - index - 1) * high))
        upper = min(high, remaining - (count - index - 1) * low)
        value = rng.uniform(lower, max(lower, upper))
        timings.append(value)
        remaining -= value
    rng.shuffle(timings)
    order = []
    while len(order) < count:
        cycle = rng.sample(positions, len(positions))
        if order and len(cycle) > 1 and cycle[0] == order[-1]:
            cycle.append(cycle.pop(0))
        order.extend(cycle)
    arrow_rng = random.Random(f"{settings['seed']}:arrow-offset")
    schedule = [
        dict(point, plan_index=index, planned_fixation_s=dwell,
             planned_arrow_offset_s=max(0., dwell - arrow_rng.uniform(*ARROW_LEAD_RANGE_S)),
             direction=rng.choice(DIRECTIONS))
        for index, (point, dwell) in enumerate(zip(order[:count], timings, strict=True))
    ]
    return positions, schedule


class ArrowRun:
    def __init__(self, settings):
        self.settings = deepcopy(settings)
        self.positions, self.schedule = arrow_plan(settings)
        self.trials = []
        self.pending = deque(range(len(self.schedule)))
        self.correct_count = 0
        self.correct_duration_s = 0.
        self.collected_s = 0.

    @property
    def complete(self):
        return (self.correct_count >= len(self.schedule)
                and self.collected_s + 1e-7 >= self.settings['duration_s'])

    @property
    def next_point(self):
        return self.schedule[self.pending[0]]

    def start(self, elapsed):
        point = self.next_point
        plan_index = self.pending.popleft()
        trial = dict(point, target_id=len(self.trials), plan_index=plan_index, start_s=elapsed, end_s=None,
                     arrow_onset_s=None, arrow_offset_s=None,
                     response_open_s=None, response_s=None, response_closed_s=None,
                     answer=None, correct=False,
                     accepted_start_s=None, accepted_end_s=None)
        self.trials.append(trial)
        return trial

    def end(self, elapsed):
        self.trials[-1]['end_s'] = max(self.trials[-1]['start_s'], elapsed)

    def response_open(self, elapsed):
        self.trials[-1]['response_open_s'] = elapsed

    def answer(self, direction, elapsed, *, arrow_shown=True):
        trial = self.trials[-1]
        if (trial['response_open_s'] is None or trial['response_closed_s'] is not None
                or direction not in (*DIRECTIONS, 'unseen')):
            return False
        trial.update(answer=direction, response_s=elapsed, response_closed_s=elapsed,
                     correct=arrow_shown and direction == trial['direction'])
        if trial['correct']:
            self.correct_count += 1
            self.correct_duration_s += trial['end_s'] - trial['start_s']
            self.collected_s = min(self.correct_duration_s, self.settings['duration_s'])
        else:
            self.pending.append(trial['plan_index'])
        if not self.pending and not self.complete:
            self.pending.extend(range(len(self.schedule)))
        return trial['correct']

    def payload(self):
        # Retain an interval from every correct slot, sharing any trim across
        # them so a longer span never displaces the remaining screen positions.
        trials = deepcopy(self.trials)
        if self.correct_duration_s:
            fraction = self.collected_s / self.correct_duration_s
            for trial in trials:
                if trial['correct']:
                    trial['accepted_start_s'] = trial['start_s']
                    trial['accepted_end_s'] = trial['start_s'] + (trial['end_s'] - trial['start_s']) * fraction
        return dict(version=VERSION, settings=deepcopy(self.settings), seed=self.settings['seed'],
                    requested_valid_s=self.settings['duration_s'], collected_valid_s=self.collected_s,
                    correct_fixation_s=self.correct_duration_s, completed=self.complete,
                    layout=self.settings['layout'], point_count=len(self.positions),
                    coordinate_system='screen_normalized_top_left', attempted_count=len(trials),
                    required_correct_count=len(self.schedule), correct_count=self.correct_count,
                    arrow_timing='during_fixation', start_preview_s=PREVIEW_S, between_trial_preview_s=PREVIEW_S,
                    arrow_visible_s=self.settings['arrow_visible_s'],
                    positions=deepcopy(self.positions), planned_schedule=deepcopy(self.schedule),
                    trials=trials)


def finalize_capture_labels(path, payload):
    """Keep all frames and positions, labeling only accepted fixation intervals."""
    kept = {trial['target_id']: (trial['accepted_start_s'], trial['accepted_end_s'])
            for trial in payload['trials'] if trial['correct'] and trial['accepted_start_s'] is not None}
    pending = path.with_name(path.name + '.labeling')
    try:
        with (path.open(encoding='utf-8-sig', newline='') as source,
              pending.open('w', encoding='utf-8-sig', newline='') as output):
            reader = csv.DictReader(source)
            writer = csv.DictWriter(output, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                bounds = kept.get(int(row['target_id']))
                elapsed = float(row['elapsed_s'])
                row['label_valid'] = int(row['label_valid'] == '1'
                                         and bounds is not None and bounds[0] <= elapsed < bounds[1])
                writer.writerow(row)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)
