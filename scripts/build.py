"""Build the public website from an explicit file list and validated result records."""
import hashlib
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from collections import OrderedDict
from urllib.parse import unquote, urlsplit
from public_schema import validate_edition, validate_manifest, validate_targets, validate_game_log_index, validate_game_log, validate_game_log_catalog
from plus_money_schema import publication_files as plus_money_files
from projection_schema import publication_files as projection_files
from sgp_research_schema import publication_files as sgp_research_files

from profile_schema import validate_profile,validate_profile_index
from career_schema import validate_career_history,validate_career_index,validate_defender_games,validate_defender_index
from matchup_schema import validate_matchups
from availability_schema import validate_availability
from edition_validation import prevalidate, read_edition
ROOT_ICONS={'favicon.ico','apple-touch-icon.png'}

class Links(HTMLParser):
    def __init__(self): super().__init__();self.links=[]
    def handle_starttag(self,tag,attrs): self.links.extend(v for k,v in attrs if k in {'href','src'} and v)

def canonical(body): return json.dumps(body,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()

def safe_file(root,name):
    if not isinstance(name,str) or Path(name).is_absolute() or '..' in Path(name).parts or '\\' in name: raise ValueError('Unsafe public path')
    path=root/name
    if any(p.is_symlink() for p in [path,*path.parents] if p==root or root in p.parents): raise ValueError('Public paths cannot be symlinks')
    if not path.is_file(): raise ValueError(f'Missing public file: {name}')
    return path

def preserve_personal_slips(body,state):
    """New algorithm/results editions must retain the owner's posted screenshot slips."""
    key=(body['channel'],body['date']);previous=state.get(key)
    if previous is None and 'personalSlips' not in body:return
    if 'personalSlips' not in body:raise ValueError('A later edition cannot remove posted personal slips')
    slips={s['id']:s for s in body['personalSlips']}
    rows={r['id']:{k:v for k,v in r.items() if k not in {'result','postedAt'}} for r in body['props'] if r['group']=='ry'}
    publication=body['personalPublication']
    if previous:
        if any(slips.get(k)!=v for k,v in previous['slips'].items()) or any(rows.get(k)!=v for k,v in previous['rows'].items()):raise ValueError('Posted personal contracts and screenshot quotes must remain unchanged')
        saved=previous['publication']
        if publication['recordedAt']!=saved['recordedAt'] or saved['publishedAt'] is not None and publication['publishedAt']!=saved['publishedAt']:raise ValueError('Verified personal publication clock must remain unchanged')
    state[key]={'slips':slips,'rows':rows,'publication':publication}

def publication_files(root, source_hashes=None):
    index=json.loads(safe_file(root,'data/editions/manifest.json').read_text());validate_manifest(index)
    files=['data/editions/manifest.json','data/stat-targets.json'];published=set();personal_state={}
    # Same full checks, spread over the runner's cores; the serial loop below re-reads and
    # re-hashes every file and reuses a result only for byte-identical content.
    prevalidate(root,['data/editions/'+entry['path'] for entry in index['editions']],safe_file=safe_file,validate=validate_edition,canonical=canonical)
    for entry in index['editions']:
        name='data/editions/'+entry['path']
        checked=read_edition(root,name,safe_file=safe_file,validate=validate_edition,canonical=canonical)
        if source_hashes is not None:source_hashes[name]=checked.byte_sha256
        preserve_personal_slips(checked.personal_body(),personal_state)
        if (checked.channel,checked.date,checked.version)!=(entry['channel'],entry['date'],entry['version']): raise ValueError('Edition identity mismatch')
        if checked.count!=entry['count'] or checked.research_count!=entry['researchCount']: raise ValueError('Edition count mismatch')
        published.update(checked.targets);files.append(name)
    targets=json.loads(safe_file(root,'data/stat-targets.json').read_text());validate_targets(targets)
    if any((t['date'],t['eventId'],t['playerId']) not in published for t in targets['targets']): raise ValueError('Unpublished candidate identity in public targets')
    return files

def board_views(root, only=None):
    """Small, derived views; the complete hash-verified editions stay unchanged.

    Keep personal rows as attribution evidence for equivalent favorite contracts.
    Passed research is fetched only on the separate Research page.
    """
    index=json.loads((root/'data/editions/manifest.json').read_text())
    latest={}
    for entry in index['editions']: latest[(entry['channel'],entry['date'])]=entry
    views={}
    for entry in latest.values():
        if entry['channel']!='daily': continue
        if only is not None and (entry['channel'],entry['date']) not in only: continue
        body=json.loads((root/'data/editions'/entry['path']).read_text())
        edition={key:value for key,value in body.items() if key!='version'}
        edition['props']=[p for p in body['props'] if p['group']=='ry' or p.get('category')!='not_a_pick']
        views['data/boards/'+entry['path']]={'schemaVersion':'public-board-1','sourceVersion':entry['version'],'edition':edition}
    return views

_published_views_cache=OrderedDict()

def published_pick_views(root, source_hashes=None):
    """Reuse only immutable derived bytes after the normal archive validation."""
    node=shutil.which('node')
    if not node:raise ValueError('Node is required for published-pick history')
    inputs=['scripts/board-revisions.cjs','scripts/published-picks.cjs','scripts/refresh-results.cjs','assets/published-picks.js','assets/published-parlays.js',
            'data/editions/manifest.json','data/plus-money/manifest.json','data/sgp-research/manifest.json','assets/parlay-withdrawals.json']
    for optional in ('data/published-selection-results.json','data/parlay-withdrawal-reasons.json','data/pick-withdrawal-reasons.json'):
        if (root/optional).exists() or (root/optional).is_symlink():inputs.append(optional)
    pin=hashlib.sha256(canonical(source_hashes)).hexdigest() if source_hashes is not None else None
    key=(pin,tuple((name,hashlib.sha256(safe_file(root,name).read_bytes()).hexdigest()) for name in inputs if (root/name).exists() or (root/name).is_symlink()))
    if pin is not None and key in _published_views_cache:
        _published_views_cache.move_to_end(key)
        return json.loads(_published_views_cache[key])
    command=[node,str(root/'scripts/published-picks.cjs'),str(root)]
    if source_hashes is not None:command.append('--verified-source-hashes')
    try:
        output=subprocess.run(command,input=json.dumps(source_hashes) if source_hashes is not None else None,check=True,capture_output=True,text=True)
    except subprocess.CalledProcessError as error:
        raise ValueError('Published history validation failed:\n'+(error.stderr.strip()[-12000:] or str(error))) from error
    if pin is not None:
        _published_views_cache[key]=output.stdout
        while len(_published_views_cache)>2:_published_views_cache.popitem(last=False)
    return json.loads(output.stdout)

def history_script(html):
    """Load history before whichever board client a page uses first."""
    if re.search(r'\bsrc=["\'][^"\']*assets/published-picks\.js',html):return html
    return re.sub(r'(<script\b[^>]*\bsrc=["\'])([^"\']*assets/)(?:publication|plus-money)\.js(?:\?[^"\']*)?(["\'][^>]*></script>)',
        lambda m: '<link rel="stylesheet" href="'+m[2]+'published-history.css"><script defer src="'+m[2]+'published-picks.js"></script><script defer src="'+m[2]+'published-parlays.js"></script>'+m[0],html,count=1)


def transport_script(html):
    if re.search(r'\bsrc=["\'][^"\']*assets/json-transport\.js',html):return html
    return re.sub(r'(<script\b[^>]*\bsrc=["\'])([^"\']*assets/)publication\.js(?:\?[^"\']*)?(["\'][^>]*></script>)',
        lambda m:'<script defer src="'+m[2]+'json-transport.js"></script>'+m[0],html,count=1)

def profile_views(root):
    # Reuse only exact, already-reviewed proposition records; no research execution.
    if not (root/'data/player-profiles/index.json').exists():return {}
    directory=json.loads((root/'data/player-profiles/index.json').read_text());editions={};views={}
    for entry in directory['players']:
        body=json.loads((root/'data/player-profiles'/entry['path']).read_text());u=body.get('upcoming')
        if not u:continue
        if u['editionPath'] not in editions:editions[u['editionPath']]=json.loads((root/'data/editions'/u['editionPath']).read_text())
        edition=editions[u['editionPath']];ids=set(u['pickIds']+u['researchIds']+[m['referenceId'] for m in u['markets']])
        props=[p for p in edition['props'] if p['playerId']==body['playerId'] and (p['id'] in ids or p['group']=='ry')]
        views['data/profile-views/'+u['editionVersion']+'/'+body['playerId'].split(':')[1]+'.json']={'schemaVersion':'public-profile-view-1','version':u['editionVersion'],'playerId':body['playerId'],'date':u['date'],'props':props}
    return views

def portrait_view(root):
    """Small derived artwork directory from already-validated public bios."""
    if not (root/'data/player-profiles/index.json').exists():return {}
    index=json.loads((root/'data/player-profiles/index.json').read_text())
    players=[];teams={}
    aliases={'WSH':'WAS','GS':'GSW','SA':'SAS','NO':'NOP','NY':'NYK','UTAH':'UTA'}
    for entry in index['players']:
        body=json.loads((root/'data/player-profiles'/entry['path']).read_text());bio=body.get('bio',{})
        # Names and ids only: the site shows its own player and team artwork, so no outside image links are published here.
        player={'id':body['playerId'],'name':body['player']}
        if bio.get('espnId'):player['espnId']=bio['espnId']
        players.append(player)
        if bio.get('teamAbbreviation') and bio.get('team'):
            abbreviation=aliases.get(bio['teamAbbreviation'],bio['teamAbbreviation'])
            teams[abbreviation]={'abbreviation':abbreviation,'name':bio['team']}
    games=json.loads((root/'data/matchups.json').read_text())['games'] if (root/'data/matchups.json').exists() else []
    return {'data/player-portraits.json':{'schemaVersion':'public-player-portraits-1','players':players,'teams':list(teams.values()),'games':games}}

POSITION_FAMILY={'Guard':'G','Forward':'F','Center':'C','G':'G','F':'F','C':'C','G-F':'G-F','F-G':'G-F','F-C':'F-C','C-F':'F-C'}
TEAM_ALIASES={'WSH':'WAS','GS':'GSW','SA':'SAS','NO':'NOP','NY':'NYK','UTAH':'UTA','PHO':'PHX','BRK':'BKN','CHO':'CHA'}
TEAM_NAMES={'Atlanta Hawks':'ATL','Boston Celtics':'BOS','Brooklyn Nets':'BKN','Charlotte Hornets':'CHA','Chicago Bulls':'CHI','Cleveland Cavaliers':'CLE','Dallas Mavericks':'DAL','Denver Nuggets':'DEN','Detroit Pistons':'DET','Golden State Warriors':'GSW','Houston Rockets':'HOU','Indiana Pacers':'IND','LA Clippers':'LAC','Los Angeles Clippers':'LAC','Los Angeles Lakers':'LAL','Memphis Grizzlies':'MEM','Miami Heat':'MIA','Milwaukee Bucks':'MIL','Minnesota Timberwolves':'MIN','New Orleans Pelicans':'NOP','New York Knicks':'NYK','Oklahoma City Thunder':'OKC','Orlando Magic':'ORL','Philadelphia 76ers':'PHI','Phoenix Suns':'PHX','Portland Trail Blazers':'POR','Sacramento Kings':'SAC','San Antonio Spurs':'SAS','Toronto Raptors':'TOR','Utah Jazz':'UTA','Washington Wizards':'WAS'}
def canonical_team(value):
    """Abbreviation, alias or full team name -> canonical abbreviation (None when it is not an NBA team)."""
    from profile_schema import NBA_TEAMS
    value=TEAM_ALIASES.get(value,value)
    return value if value in NBA_TEAMS else TEAM_NAMES.get(value)

def board_teams(root,limit=3):
    """Current team per player from the newest published daily boards (each pick row carries its team). The bios are
    only as fresh as the last profile refresh; the boards are posted every day."""
    from profile_schema import NBA_TEAMS
    manifest=root/'data/editions/manifest.json'
    if not manifest.exists():return {}
    entries=[e for e in json.loads(manifest.read_text())['editions'] if e.get('channel')=='daily']
    entries.sort(key=lambda e:(e['date'],e['updatedAt']),reverse=True);teams={}
    for entry in entries[:limit]:
        path=root/'data/editions'/entry['path']
        if not path.exists():continue
        for prop in json.loads(path.read_text()).get('props',[]):
            player=prop.get('playerId');team=canonical_team(prop.get('team'))
            if isinstance(player,str) and re.fullmatch(r'nba:\d{1,12}',player) and team and player not in teams:teams[player]=team
    return teams

def identity_view(root):
    """Small derived directory for the icon system: current team, jersey number and ESPN position family per player.
    Jersey and position come only from already-validated public bios; the team prefers the newest published boards
    (fresher than the bios). Missing facts are left out, never guessed."""
    if not (root/'data/player-profiles/index.json').exists():return {}
    from profile_schema import validate_player_identity,NBA_TEAMS
    index=json.loads((root/'data/player-profiles/index.json').read_text());by_id={}
    for entry in index['players']:
        body=json.loads((root/'data/player-profiles'/entry['path']).read_text());bio=body.get('bio',{});player={'id':body['playerId']}
        team=canonical_team(bio.get('teamAbbreviation')) or canonical_team(entry.get('team'))
        if team:player['team']=team
        jersey=str(bio.get('jersey','')).strip().lstrip('#')
        if re.fullmatch(r'\d{1,2}',jersey):player['jersey']=jersey
        position=POSITION_FAMILY.get(bio.get('position')) or POSITION_FAMILY.get(body.get('basicPosition'))
        if position:player['pos']=position
        by_id[player['id']]=player
    for player_id,team in board_teams(root).items():by_id.setdefault(player_id,{'id':player_id})['team']=team
    players=[p for p in by_id.values() if len(p)>1]
    view={'schemaVersion':'public-player-identity-1','asOfDate':index['asOfDate'],'players':sorted(players,key=lambda p:p['id'])}
    validate_player_identity(view);return {'data/player-identity.json':view}

def matchup_files(root):
    name='data/matchups.json'
    if not (root/name).exists():return []
    validate_matchups(json.loads(safe_file(root,name).read_text()));return [name]

def availability_files(root):
    name='data/player-availability.json'
    if not (root/name).exists():return []
    validate_availability(json.loads(safe_file(root,name).read_text()));return [name]

def personal_price_view(root):
    """First saved quote for each exact posted personal slip, independent of later odds views."""
    manifest=json.loads((root/'data/editions/manifest.json').read_text());saved={}
    # Warm cache after publication_files (the build): workers only re-hash. Cold (a caller on its own): full parallel checks.
    prevalidate(root,['data/editions/'+entry['path'] for entry in manifest['editions']],safe_file=safe_file,validate=validate_edition,canonical=canonical)
    for entry in sorted(manifest['editions'],key=lambda e:e['updatedAt']):
        checked=read_edition(root,'data/editions/'+entry['path'],safe_file=safe_file,validate=validate_edition,canonical=canonical)
        add_personal_prices(saved,entry,checked.personal_body())
    return {'data/personal-tracking-prices.json':{'schemaVersion':'public-personal-tracking-prices-1','tickets':list(saved.values())}}

def add_personal_prices(saved,entry,body):
    """First saved quote per exact slip, in updatedAt order (the live fast lane appends new editions with this too)."""
    if 'personalSlips' in body:
        for slip in body['personalSlips']:
            if slip.get('recordKind')=='selection_snapshot':continue
            leg_ids=sorted(p['pickId'] for p in slip['legs']);key=(slip['id'],tuple(leg_ids))
            saved.setdefault(key,{'ticketId':slip['id'],'legIds':leg_ids,'americanOdds':slip['americanOdds'],'sourceVersion':entry['version'],'firstSavedAt':entry['updatedAt']})
        return
    legs=[p for p in body['props'] if p['group']=='ry'];price=body.get('sharedBetslipOdds')
    if not legs or type(price) not in (int,float) or abs(price)<100:return
    ticket_id='ry:'+body['date']+':'+(body.get('sharedBetslipUrl') or body.get('favoritesPostedAt') or 'posted-slip')
    leg_ids=sorted(p['id'] for p in legs);key=(ticket_id,tuple(leg_ids))
    saved.setdefault(key,{'ticketId':ticket_id,'legIds':leg_ids,'americanOdds':price,'sourceVersion':entry['version'],'firstSavedAt':entry['updatedAt']})

def game_log_files(root):
    if not (root/'data/player-logs/catalog.json').exists():return []
    catalog=json.loads(safe_file(root,'data/player-logs/catalog.json').read_text());validate_game_log_catalog(catalog)
    files=['data/player-logs/catalog.json','data/player-logs/index.json']
    for season in catalog['seasons']:
        index_name='data/player-logs/'+season['path'];index=json.loads(safe_file(root,index_name).read_text());validate_game_log_index(index)
        if any(index[k]!=season[k] for k in ('season','capturedAt','dataThrough','games','appearances')) or len(index['players'])!=season['players']:raise ValueError('Season coverage mismatch')
        files.append(index_name);events=set()
        for entry in index['players']:
            name='data/player-logs/'+entry['path'];body=json.loads(safe_file(root,name).read_text());validate_game_log(body)
            if body['playerId']!=entry['id'] or body['player']!=entry['name'] or body['season']!=index['season'] or body['version']!=entry['version'] or len(body['games'])!=entry['games']:raise ValueError('Game-log identity mismatch')
            if hashlib.sha256(canonical({k:v for k,v in body.items() if k!='version'})).hexdigest()[:16]!=entry['version']:raise ValueError('Game-log digest mismatch')
            if max(g['date'] for g in body['games'])!=entry['lastGameDate'] or sorted({g['team'] for g in body['games']})!=entry['teams']:raise ValueError('Game-log coverage mismatch')
            events.update(g['eventId'] for g in body['games']);files.append(name)
        if len(events)!=index['games']:raise ValueError('League game count mismatch')
    # Previously referenced log bodies remain valid immutable URLs after an index refresh.
    # Admit only schema-validated, correctly addressed public box scores into the artifact.
    known=set(files)
    for archived in sorted((root/'data/player-logs').glob('*/*/*.json')):
        name=archived.relative_to(root).as_posix()
        if name in known:continue
        body=json.loads(safe_file(root,name).read_text());validate_game_log(body)
        expected=f"data/player-logs/{body['season']}/{body['playerId'].split(':',1)[1]}/{body['version']}.json"
        if name!=expected or hashlib.sha256(canonical({k:v for k,v in body.items() if k!='version'})).hexdigest()[:16]!=body['version']:
            raise ValueError('Archived game-log identity/digest mismatch')
        files.append(name)
    newest=max(catalog['seasons'],key=lambda e:e['season'])
    if safe_file(root,'data/player-logs/index.json').read_bytes()!=safe_file(root,'data/player-logs/'+newest['path']).read_bytes():raise ValueError('Latest season alias mismatch')
    return files

def career_files(root):
    if not (root/'data/career-matchups/index.json').exists():return []
    index=json.loads(safe_file(root,'data/career-matchups/index.json').read_text());validate_career_index(index);files=['data/career-matchups/index.json']
    for entry in index['matchups']:
        name='data/career-matchups/'+entry['path'];body=json.loads(safe_file(root,name).read_text());validate_career_history(body)
        if body['playerId']!=entry['playerId'] or body['opponent']!=entry['opponent'] or body['version']!=entry['version'] or hashlib.sha256(canonical({k:v for k,v in body.items() if k!='version'})).hexdigest()[:16]!=entry['version']:raise ValueError('Career history identity/digest mismatch')
        files.append(name)
    return files

def defender_files(root):
    if not (root/'data/defender-games/index.json').exists():return []
    index=json.loads(safe_file(root,'data/defender-games/index.json').read_text());validate_defender_index(index);files=['data/defender-games/index.json']
    for entry in index['matchups']:
        name='data/defender-games/'+entry['path'];body=json.loads(safe_file(root,name).read_text());validate_defender_games(body)
        if any(body[k]!=entry[k] for k in ('playerId','defenderId','version')) or hashlib.sha256(canonical({k:v for k,v in body.items() if k!='version'})).hexdigest()[:16]!=entry['version']:raise ValueError('Defender history identity/digest mismatch')
        files.append(name)
    return files

def profile_files(root):
    if not (root/'data/player-profiles/index.json').exists():return []
    index=json.loads(safe_file(root,'data/player-profiles/index.json').read_text());validate_profile_index(index)
    files=['data/player-profiles/index.json'];editions={}
    for p in index['players']:
        name='data/player-profiles/'+p['path'];body=json.loads(safe_file(root,name).read_text());validate_profile(body)
        if body['playerId']!=p['id'] or body['player']!=p['name'] or body['asOfDate']!=index['asOfDate'] or body['version']!=p['version'] or hashlib.sha256(canonical({k:v for k,v in body.items() if k!='version'})).hexdigest()[:16]!=p['version']:raise ValueError('Profile identity/digest mismatch')
        u=body.get('upcoming')
        if u:
            path=u['editionPath']
            if path not in editions:editions[path]=json.loads(safe_file(root,'data/editions/'+path).read_text())
            edition=editions[path];props={r['id']:r for r in edition['props']}
            if edition['version']!=u['editionVersion']:raise ValueError('Profile edition mismatch')
            for key in ('pickIds','researchIds'):
                for identifier in u[key]:
                    row=props.get(identifier,{})
                    if row.get('playerId')!=body['playerId'] or row.get('date')!=u['date'] or row.get('team')!=u['team'] or row.get('opponent')!=u['opponent'] or key=='pickIds' and row.get('category') not in {'value_safe','high_probability_aggressive'}:raise ValueError('Profile pick identity mismatch')
            h=u.get('opponentHistory')
            if h:
                history=json.loads(safe_file(root,'data/career-matchups/'+h['path']).read_text());validate_career_history(history)
                if history['playerId']!=body['playerId'] or history['opponent']!=u['opponentAbbreviation'] or history['version']!=h['version'] or len(history['games'])!=h['games'] or history['through']!=h['through'] or history['requestedFromSeason']!=h['fromSeason'] or history['missingSeasons']!=h['missingSeasons']:raise ValueError('Profile career-history reference mismatch')
                components={'PTS':['PTS'],'REB':['REB'],'AST':['AST'],'3PM':['3PM'],'BLK':['BLK'],'STL':['STL'],'PRA':['PTS','REB','AST'],'PR':['PTS','REB'],'PA':['PTS','AST'],'RA':['REB','AST'],'MIN':['MIN']}
                for stat,fields in components.items():
                    vals=[sum(g['stats'][k] for k in fields) for g in history['games'] if all(type(g['stats'].get(k)) in (int,float) for k in fields)];average=sum(vals)/len(vals) if vals else None
                    if h['averages'][stat]!=average:raise ValueError('Profile career average mismatch')
            for m in u['markets']:
                row=props.get(m['referenceId'],{})
                if row.get('playerId')!=body['playerId'] or row.get('market')!=m['market'] or row.get('estimate',{}).get('projection')!=m['projection']:raise ValueError('Profile projection mismatch')
        files.append(name)
    return files

def assert_publication_time(entries, now=None):
    now=now or datetime.now(timezone.utc)
    if now.tzinfo is None:raise ValueError('Publication clock must have a timezone')
    eastern=now.astimezone(ZoneInfo('America/New_York'))
    for entry in entries:
        if entry['channel']!='daily':continue
        day=entry['date']
        if day>eastern.date().isoformat() or day==eastern.date().isoformat() and eastern.hour<10:
            raise ValueError(f'Daily picks for {day} cannot publish before 10:00 AM America/New_York on that date')

def assert_personal_estimates(body):
    # Owner-reported tracking is distinct from model-researched recommendations.
    # Its exact ticket references and missing estimates must remain explicit.
    from public_schema import validate_personal_slips
    tracking={leg['pickId'] for slip in body.get('personalSlips',[]) for leg in slip['legs']}
    if tracking:validate_personal_slips(body)
    snapshots={leg['pickId'] for slip in body.get('personalSlips',[]) if slip.get('recordKind')=='selection_snapshot' for leg in slip['legs']}
    # Only the complete schema-validated ticket-only shape may lack a model.
    # A row marker alone, legacy ticket or model selection gets no exception.
    if snapshots:validate_edition(body)
    for row in body['props']:
        if row['group']!='ry':continue
        if row.get('id') in snapshots:continue
        if row.get('sourceType')=='user_supplied_unsubmitted_favorite' and row['id'] in tracking and 'estimate' not in row:
            continue
        estimate=row.get('estimate') or {}
        if not {'winProbability','pushProbability','lossProbability','projection','asOf','status'}<=set(estimate):
            raise ValueError('Personal picks require reviewed probabilities and projections before publication: '+row['player'])

def build(root, publish=False, now=None, validate_only=False):
    root=Path(root).resolve();destination=root/'dist'
    if destination.is_symlink(): raise ValueError('Destination cannot be a symlink')
    manifest=json.loads(safe_file(root,'site-manifest.json').read_text())
    if set(manifest)!={'files'} or not isinstance(manifest['files'],list): raise ValueError('Invalid site file list')
    source_hashes={}
    files=manifest['files']+publication_files(root,source_hashes)+plus_money_files(root,safe_file)+sgp_research_files(root,safe_file)+game_log_files(root)+profile_files(root)+career_files(root)+defender_files(root)+matchup_files(root)+availability_files(root)+projection_files(root,safe_file)
    if publish:
        entries=json.loads((root/'data/editions/manifest.json').read_text())['editions'];assert_publication_time(entries,now)
        today=(now or datetime.now(timezone.utc)).astimezone(ZoneInfo('America/New_York')).date().isoformat()
        current=[e for e in entries if e['channel']=='daily' and e['date']==today]
        if current:assert_personal_estimates(json.loads((root/'data/editions'/current[-1]['path']).read_text()))
    if len(set(files))!=len(files): raise ValueError('Duplicate public file')
    for name in manifest['files']:
        if name.startswith(('server/','private-lab/')): raise ValueError('Protected Lab code and data cannot enter the static artifact')
        # Root favicon.ico / apple-touch-icon.png: the conventional paths browsers, link previews and the private
        # redesign request when a page gives no icon tags. Copies of assets/icons/heritage-*.png and calendar-classic-180.png.
        if name in ROOT_ICONS: continue
        if name.startswith('data/') or not (name.endswith('.html') or name.startswith('assets/')): raise ValueError('Only reviewed pages and assets belong in site-manifest')
    # Validate everything before replacing the previous build.
    paths=[safe_file(root,name) for name in files]
    views={**board_views(root),**profile_views(root),**portrait_view(root),**identity_view(root),**personal_price_view(root),**published_pick_views(root,source_hashes)}
    if validate_only:
        # Results jobs need every validation, not a second full archive copy.
        # Keep the disposable tree on the source filesystem so validated edition
        # bytes can be linked. Only copied pages and new derived views are written.
        with tempfile.TemporaryDirectory(prefix='.sbos-validate-',dir=root) as temporary:
            _write_tree(root,Path(temporary)/'dist',paths,views,link_archives=set(source_hashes))
    else:
        _write_tree(root,destination,paths,views)
    return len(files)+len(views)+1

def _write_tree(root,destination,paths,views,link_archives=frozenset()):
    if set(views)&link_archives:
        raise ValueError('Derived views cannot overwrite linked immutable editions')
    if destination.exists(): shutil.rmtree(destination)
    destination.mkdir()
    for source in paths:
        name=source.relative_to(root);target=destination/name;target.parent.mkdir(parents=True,exist_ok=True)
        if name.as_posix() in link_archives:os.link(source,target)
        else:shutil.copyfile(source,target)
    for name,view in views.items():
        target=destination/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(canonical(view))
    (destination/'.nojekyll').touch();errors=[]
    for page in destination.rglob('*.html'):
        def version_asset(match):
            url=urlsplit(match['path']);asset=(page.parent/unquote(url.path)).resolve()
            if url.scheme or url.netloc or destination not in asset.parents or not asset.is_file(): return match[0]
            return match['prefix']+match['path']+'?v='+hashlib.sha256(asset.read_bytes()).hexdigest()[:12]+match['end']
        html=re.sub(r'''(?P<prefix>\b(?:src|href)=["'])(?P<path>[^"'?]+\.(?:js|css))(?:\?[^"']*)?(?P<end>["'])''',version_asset,transport_script(history_script(page.read_text())));page.write_text(html)
        parser=Links();parser.feed(html)
        for value in parser.links:
            url=urlsplit(value)
            if url.scheme or url.netloc or not url.path: continue
            target=(page.parent/unquote(url.path)).resolve()
            if url.path.startswith('/') or (destination not in target.parents and target!=destination): errors.append(f'{page.relative_to(destination)}: escaping project link {value}')
            elif target==destination/'private-lab':
                # This route is owned by the authenticated server (or an approved
                # external-host redirect), never by the static Pages artifact.
                continue
            elif not target.exists(): errors.append(f'{page.relative_to(destination)}: missing link {value}')
    if errors: raise ValueError('\n'.join(errors))

if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--publish',action='store_true',help='Enforce the 10 AM Eastern daily release window')
    parser.add_argument('--validate-only',action='store_true',help='Run all build checks in a disposable tree without copying immutable editions or replacing dist')
    args=parser.parse_args()
    count=build(Path(__file__).resolve().parents[1],publish=args.publish,validate_only=args.validate_only)
    print(f'Validated {count} reviewed public files; no build artifact created.' if args.validate_only else f'Built {count} reviewed public files.')
