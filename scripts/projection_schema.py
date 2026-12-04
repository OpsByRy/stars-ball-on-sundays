"""Odds-free daily player projections for the profile Upcoming Matchup card.

One body per forecast (data/projections/<date>/<version>.json, immutable) and an append-only
manifest (data/projections/manifest.json). Display only: a projected stat total, projected
minutes and a plain-language note per player. No odds, quotes, probabilities, distributions,
holds or other model internals are allowed.
"""
import hashlib
import json
import re
from public_schema import keys, day, stamp, text, number

SCHEMA = 'public-projections-1'
MANIFEST_SCHEMA = 'public-projections-manifest-1'
STATS = ('PTS', 'REB', 'AST', '3PM', 'BLK', 'STL')
# Generous ceilings: a value above these is a defect, not a projection.
CEILINGS = {'PTS': 80, 'REB': 35, 'AST': 30, '3PM': 15, 'BLK': 12, 'STL': 12}
STATUSES = {'projected', 'provisional', 'unavailable'}
BODY_FIELDS = {'schemaVersion', 'date', 'version', 'forecastAt', 'cutoff', 'model', 'players'}
PLAYER_FIELDS = {'playerId', 'eventId', 'team', 'opponent', 'home', 'startTime', 'expectedMinutes', 'status', 'note', 'projections'}
ENTRY_FIELDS = {'date', 'version', 'path', 'forecastAt', 'updatedAt', 'players'}
VERSION = re.compile(r'[0-9a-f]{16}')


def version_of(body):
    unsigned = {k: v for k, v in body.items() if k != 'version'}
    return hashlib.sha256(json.dumps(unsigned, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()).hexdigest()[:16]


def validate_projections(body):
    keys(body, BODY_FIELDS, BODY_FIELDS)
    if body['schemaVersion'] != SCHEMA or body['model'] not in {'F5', 'forecast'}:
        raise ValueError('Invalid projections')
    day(body['date'])
    stamp(body['forecastAt'])
    stamp(body['cutoff'])
    if not isinstance(body['version'], str) or not VERSION.fullmatch(body['version']) or body['version'] != version_of(body):
        raise ValueError('Invalid projections version')
    if not isinstance(body['players'], list) or not 0 < len(body['players']) <= 1500:
        raise ValueError('Invalid projection players')
    seen = set()
    for p in body['players']:
        keys(p, PLAYER_FIELDS, PLAYER_FIELDS)
        if not isinstance(p['playerId'], str) or not re.fullmatch(r'nba:\d{1,12}', p['playerId']) \
                or not isinstance(p['eventId'], str) or not re.fullmatch(r'nba:\d{10}', p['eventId']):
            raise ValueError('Invalid projection identity')
        if (p['eventId'], p['playerId']) in seen:
            raise ValueError('Duplicate projection player')
        seen.add((p['eventId'], p['playerId']))
        for team in (p['team'], p['opponent']):
            if team is not None and (not isinstance(team, str) or not re.fullmatch(r'[A-Z]{2,4}', team)):
                raise ValueError('Invalid projection team')
        if p['home'] not in {None, True, False}:
            raise ValueError('Invalid projection home flag')
        stamp(p['startTime'])
        if p['expectedMinutes'] is not None and (not number(p['expectedMinutes']) or not 0 <= p['expectedMinutes'] <= 60):
            raise ValueError('Invalid projected minutes')
        if p['status'] not in STATUSES:
            raise ValueError('Invalid projection status')
        if p['note'] is not None:
            text(p['note'], 200)
        if not isinstance(p['projections'], dict) or set(p['projections']) != set(STATS):
            raise ValueError('Public schema contains unknown or missing fields')
        for stat, value in p['projections'].items():
            if value is not None and (not number(value) or not 0 <= value <= CEILINGS[stat]):
                raise ValueError('Invalid projection value')
        empty = all(v is None for v in p['projections'].values())
        if empty != (p['status'] == 'unavailable') or (p['status'] == 'projected') != (p['note'] is None):
            raise ValueError('Projection status does not match its values and note')


def validate_projection_manifest(body):
    keys(body, {'schemaVersion', 'editions'}, {'schemaVersion', 'editions'})
    if body['schemaVersion'] != MANIFEST_SCHEMA or not isinstance(body['editions'], list) or len(body['editions']) > 20000:
        raise ValueError('Invalid projections manifest')
    seen = set()
    for e in body['editions']:
        keys(e, ENTRY_FIELDS, ENTRY_FIELDS)
        day(e['date'])
        stamp(e['forecastAt'])
        if e['updatedAt'] is None:
            raise ValueError('Projection entry requires updatedAt')
        stamp(e['updatedAt'])
        if not isinstance(e['version'], str) or not VERSION.fullmatch(e['version']) or e['path'] != f"{e['date']}/{e['version']}.json":
            raise ValueError('Invalid projection path')
        if type(e['players']) is not int or not 0 < e['players'] <= 1500:
            raise ValueError('Invalid projection count')
        if (e['date'], e['version']) in seen:
            raise ValueError('Duplicate projection entry')
        seen.add((e['date'], e['version']))


def publication_files(root, safe_file):
    """Every published projection body, checked against its manifest entry."""
    name = 'data/projections/manifest.json'
    if not (root / name).exists():
        return []
    manifest = json.loads(safe_file(root, name).read_text())
    validate_projection_manifest(manifest)
    files = [name]
    for e in manifest['editions']:
        path = 'data/projections/' + e['path']
        body = json.loads(safe_file(root, path).read_text())
        validate_projections(body)
        if body['date'] != e['date'] or body['version'] != e['version'] or body['forecastAt'] != e['forecastAt'] \
                or len(body['players']) != e['players']:
            raise ValueError('Projection body does not match its manifest entry')
        files.append(path)
    return files
