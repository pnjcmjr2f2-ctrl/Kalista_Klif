"""Direct player actions, simulated on fresh state and committed with CAS."""
from copy import deepcopy
from datetime import datetime
from kalista_characters import character_bindings, character_controller, get_mutable_character
from kalista_storage import read_state,write_state
import kalista_engine as e

def _controlled_actor(state, token, controller_id, campaign_id):
    character_id = character_bindings(state).get(token)
    if character_id is None or character_controller(state, character_id) != {
        "role": "player", "id": controller_id,
    }:
        raise ValueError("Персонаж назначен другому контроллеру")
    return get_mutable_character(state, character_id, state_campaign_id=campaign_id,
                                 active_campaign_id=campaign_id)


def apply_player_action(path, seen, aid, victims, destination=None, area_center=None, *, campaign_id=None, token="ally", controller_id="player"):
    latest,revision=read_state(path)
    if latest is None:raise ValueError('Игра не найдена')
    latest=e.migrate_save(latest)
    if latest.get('map_revision',0)!=seen.get('map_revision',0):raise ValueError('Карта изменилась; обнови экран')
    if latest['turn_serial']!=seen['turn_serial']:raise ValueError('Ход изменился; обнови экран')
    if latest.get('turn_actions',[])!=seen.get('turn_actions',[]):raise ValueError('Действия этого хода изменились; обнови экран')
    candidate = deepcopy(latest)
    ally = _controlled_actor(candidate, token, controller_id, campaign_id)
    action=next((a for a in ally['actions'] if a['id']==aid),None)
    if action is None:raise ValueError('Способность изменилась; обнови экран')
    seen_ally = _controlled_actor(seen, token, controller_id, campaign_id)
    seen_action=next((a for a in seen_ally['actions'] if a['id']==aid),None)
    if action!=seen_action:raise ValueError('Настройки способности изменились; обнови экран')
    if latest['combat_active'] and (not e.get_current_actor(latest) or e.actor_token(e.get_current_actor(latest))!=token) and not action.get('reaction'):raise ValueError('Сейчас ход другого участника')
    messages=e.perform_action(candidate,token,aid,victims,False,destination=destination,area_center=area_center)
    candidate['combat_log']=[f"[{datetime.now().strftime('%H:%M:%S')}] {m}" for m in reversed(messages)]+candidate['combat_log']
    candidate['combat_log']=candidate['combat_log'][:80]
    e.recalc(candidate)
    revision=write_state(path,candidate,revision,e.migrate_save)
    return candidate,revision,messages


def finish_player_turn(path, seen, *, campaign_id=None, token="ally", controller_id="player"):
    latest,revision=read_state(path)
    if latest is None:raise ValueError('Игра не найдена')
    latest=e.migrate_save(latest)
    _controlled_actor(latest, token, controller_id, campaign_id)
    if latest['turn_serial']!=seen['turn_serial']:raise ValueError('Ход уже изменился')
    if not latest['combat_active'] or not e.get_current_actor(latest) or e.actor_token(e.get_current_actor(latest))!=token:raise ValueError('Сейчас ход другого участника')
    messages=e.advance_turn(latest)
    latest['combat_log']=[f"[{datetime.now().strftime('%H:%M:%S')}] {m}" for m in reversed(messages)]+latest['combat_log']
    latest['combat_log']=latest['combat_log'][:80]
    return latest,write_state(path,latest,revision,e.migrate_save)
