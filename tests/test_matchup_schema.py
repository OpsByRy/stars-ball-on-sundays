import copy
import json
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from matchup_schema import validate_matchups


def directory(game_id):
    return {'schemaVersion':'public-matchup-directory-1','source':'https://www.nba.com/schedule',
            'capturedAt':'2026-12-11T15:00:00Z',
            'games':[{'date':'2026-12-11','nbaEventId':game_id,'eventIds':['nba:'+game_id],
                      'awayTeam':{'abbreviation':'NYK','name':'New York Knicks'},
                      'homeTeam':{'abbreviation':'OKC','name':'Oklahoma City Thunder'}}]}


class MatchupGameIdentity(unittest.TestCase):
    def test_published_directory_is_valid(self):
        validate_matchups(json.loads((ROOT/'data/matchups.json').read_text()))

    def test_regular_season_playoff_play_in_and_cup_final_games_are_accepted(self):
        for game_id in ('0022600341','0042600101','0052600101','0062600001'):
            with self.subTest(game_id=game_id):
                validate_matchups(directory(game_id))

    def test_preseason_all_star_and_malformed_ids_are_rejected(self):
        for game_id in ('0012600001','0032600001','1062600001','006260001','00626000011','abc2600001'):
            with self.subTest(game_id=game_id), self.assertRaisesRegex(ValueError,'Invalid NBA game identity'):
                validate_matchups(directory(game_id))


if __name__=='__main__':
    unittest.main()
