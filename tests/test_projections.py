"""Odds-free profile projections: display-only fields, append-only manifest, build and live-lane paths."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import build  # noqa: E402
import build_live  # noqa: E402
import projection_schema as schema  # noqa: E402
from test_live_lane import Repo, git  # noqa: E402


def player(pid='nba:1641824', **kw):
    p = {'playerId': pid, 'eventId': 'nba:0022600338', 'team': 'CHI', 'opponent': 'NOP', 'home': True,
         'startTime': '2026-12-04T01:00:00+00:00', 'expectedMinutes': 31.4, 'status': 'projected', 'note': None,
         'projections': {'PTS': 19.36, 'REB': 5.48, 'AST': 1.7, '3PM': 2.42, 'BLK': 1.02, 'STL': 0.66}}
    p.update(kw)
    return p


def body(players=None, day='2026-12-03'):
    b = {'schemaVersion': schema.SCHEMA, 'date': day, 'forecastAt': '2026-12-03T23:27:59+00:00',
         'cutoff': '2026-12-03T23:10:00+00:00', 'model': 'F5', 'players': players or [player()]}
    b['version'] = schema.version_of(b)
    return b


def entry(b, updated='2026-12-03T23:35:44+00:00'):
    return {'date': b['date'], 'version': b['version'], 'path': f"{b['date']}/{b['version']}.json",
            'forecastAt': b['forecastAt'], 'updatedAt': updated, 'players': len(b['players'])}


def resign(b):
    b['version'] = schema.version_of(b)
    return b


class Boundary(unittest.TestCase):
    def test_valid_projections_and_manifest(self):
        b = body([player(), player('nba:1', status='provisional', note='A key teammate is out, so the role may change.'),
                  player('nba:2', status='unavailable', note='No projection: not enough recent games in the current role.',
                         expectedMinutes=None, projections={s: None for s in schema.STATS})])
        schema.validate_projections(b)
        schema.validate_projection_manifest({'schemaVersion': schema.MANIFEST_SCHEMA, 'editions': [entry(b)]})

    def test_odds_probabilities_and_internals_are_refused(self):
        for target, field in (('body', 'americanOdds'), ('player', 'winProbability'), ('player', 'holds'),
                              ('player', 'distribution'), ('projections', 'PRA')):
            b = body()
            where = {'body': b, 'player': b['players'][0], 'projections': b['players'][0]['projections']}[target]
            where[field] = 1
            resign(b)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'unknown'):
                schema.validate_projections(b)

    def test_status_values_and_version_must_agree(self):
        cases = [
            lambda b: b['players'][0].update(status='unavailable'),  # has numbers
            lambda b: b['players'][0].update(note='Projected.'),  # projected players carry no note
            lambda b: b['players'][0].update(status='provisional'),  # provisional needs a reason
            lambda b: b['players'][0]['projections'].update(PTS=250),
            lambda b: b['players'][0]['projections'].update(REB=-1),
            lambda b: b['players'][0].update(expectedMinutes=75),
            lambda b: b['players'].append(copy.deepcopy(b['players'][0])),
            lambda b: b['players'][0].update(playerId='espn:1'),
        ]
        for change in cases:
            b = body()
            change(b)
            resign(b)
            with self.subTest(change=change), self.assertRaises(ValueError):
                schema.validate_projections(b)
        b = body()
        b['players'][0]['projections']['PTS'] = 30.0  # edited after signing
        with self.assertRaisesRegex(ValueError, 'version'):
            schema.validate_projections(b)

    def test_manifest_paths_and_duplicates(self):
        b = body()
        for bad in ({**entry(b), 'path': '../engine.sqlite3'}, {**entry(b), 'updatedAt': None}, {**entry(b), 'players': 0}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                schema.validate_projection_manifest({'schemaVersion': schema.MANIFEST_SCHEMA, 'editions': [bad]})
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            schema.validate_projection_manifest({'schemaVersion': schema.MANIFEST_SCHEMA, 'editions': [entry(b), entry(b)]})


class Build(unittest.TestCase):
    def test_publication_files_check_every_body_against_its_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(schema.publication_files(root, build.safe_file), [])
            b = body()
            (root / 'data/projections' / b['date']).mkdir(parents=True)
            (root / 'data/projections' / entry(b)['path']).write_text(json.dumps(b))
            manifest = {'schemaVersion': schema.MANIFEST_SCHEMA, 'editions': [entry(b)]}
            (root / 'data/projections/manifest.json').write_text(json.dumps(manifest))
            self.assertEqual(schema.publication_files(root, build.safe_file),
                             ['data/projections/manifest.json', 'data/projections/' + entry(b)['path']])
            manifest['editions'][0]['players'] = 2
            (root / 'data/projections/manifest.json').write_text(json.dumps(manifest))
            with self.assertRaisesRegex(ValueError, 'does not match'):
                schema.publication_files(root, build.safe_file)

    def test_the_real_site_projections_validate(self):
        self.assertIsInstance(schema.publication_files(ROOT, build.safe_file), list)


class LiveLane(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.repo.write('data/editions/manifest.json', {'editions': []})
        self.repo.write('data/projections/manifest.json', {'editions': []})
        self.base = self.repo.commit()

    def tearDown(self):
        self.repo.tmp.cleanup()

    def test_new_projection_bodies_and_manifest_updates_are_data_only(self):
        self.repo.write('data/projections/2026-12-03/' + 'c' * 16 + '.json', '{}')
        self.repo.write('data/projections/manifest.json', {'editions': [1]})
        added, modified = build_live.changed_paths(self.repo.root, self.base, self.repo.commit())
        self.assertEqual(modified, ['data/projections/manifest.json'])
        self.assertEqual(added, ['data/projections/2026-12-03/' + 'c' * 16 + '.json'])

    def test_rewritten_or_unexpected_projection_files_are_declined(self):
        self.repo.write('data/projections/2026-12-03/' + 'c' * 16 + '.json', '{}')
        base = self.repo.commit()
        cases = [
            lambda r: r.write('data/projections/2026-12-03/' + 'c' * 16 + '.json', '{"x":1}'),
            lambda r: r.write('data/projections/2026-12-03/latest.json', '{}'),
        ]
        for change in cases:
            with self.subTest(change=change):
                git(self.repo.root, 'reset', '-q', '--hard', base)
                git(self.repo.root, 'clean', '-qfd')
                change(self.repo)
                with self.assertRaises(build_live.Decline):
                    build_live.changed_paths(self.repo.root, base, self.repo.commit())


if __name__ == '__main__':
    unittest.main()
