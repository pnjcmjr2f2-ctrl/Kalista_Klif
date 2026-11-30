"""Public-only payload and validated selection for the tactical component."""
from pathlib import Path
import math
import streamlit as st
import streamlit.components.v1 as components
from kalista_map import point

_component = components.declare_component('kalista_tactical_map', path=str(Path(__file__).parent/'components'/'tactical_map'))

def tactical_map(data, source, key, center=None, radius=0, mode='move', selected=None,target=None,target_key=None,range_m=None,shape="circle",cone_length=0,cone_angle=60,private_token=None):
    from kalista_engine import participants, hp_fields, combat_side,get_current_actor,actor_token
    current=get_current_actor(data) if data['combat_active'] else None
    active=actor_token(current) if current else source
    actors=[dict(id=t,name=a['name'],position=data['positions'][t],enemy=combat_side(data,t)=='Враг',active=t==active,hp=a[hp_fields(a)[0]],hp_max=a[hp_fields(a)[1]],portrait='kalista.png' if t=='player' else (((a.get('sheet_profile') or {}).get('portrait_url') if private_token is None or private_token == t else None) or 'sheogarat.webp') if t=='ally' else '',effects=[e['name'] for e in a.get('effects',[])][:3]) for t,a in participants(data) if a[hp_fields(a)[0]]>0]
    from kalista_map_background import background, map_id
    backdrop=background(data, public=private_token is not None)
    palette=st.session_state.get('_board_palette_'+source,[]) if key.startswith('shared_map_') else []
    ability_key='battle_spell' if source=='player' else 'action_choice_'+source
    active_ability=st.session_state.get(ability_key)
    epoch=f"{data.get('map_revision',0)}:{source}:{selected or source}:{mode}:{data.get('turn_serial',0)}:{center}:{map_id(data)}:{target}:{active_ability}:{shape}:{cone_length}:{cone_angle}"
    from kalista_obstacles import walls
    from kalista_statuses import movement_limit
    from kalista_engine import participant
    obstacles = walls(data)
    markers = []
    if "world" in data:
        from kalista_characters import character_bindings
        from kalista_world import public_walls, visible_objects

        if private_token is not None:
            obstacles = public_walls(data, map_id(data), obstacles)
        markers = visible_objects(data, map_id(data), public=private_token is not None,
                                  character=character_bindings(data).get(private_token) if private_token else None)
    event=_component(markers=markers,move_limit=movement_limit(participant(data,selected or source)),obstacles=obstacles,background=backdrop,actors=actors,palette=palette,active_ability=active_ability,view_epoch=str(data.get('map_revision',0))+map_id(data)+(selected or source),target=target,range_m=range_m,shape=shape,cone_length=cone_length,cone_angle=cone_angle,source=selected or source,center=center,radius=radius,mode=mode,epoch=epoch,key=key,default=None)
    if isinstance(event,dict) and event.get('epoch')==epoch:
        if isinstance(event.get('ability'),(str,int)) and not isinstance(event.get('ability'),bool) and event.get('ability') in {a['id'] for a in palette} and event['ability']!=active_ability:
            st.session_state['_pending_ability_'+source]=event['ability'];st.rerun()
        if mode=='target' and target_key and isinstance(event.get('target'),str) and event.get('target') in {a['id'] for a in actors}:
            if st.session_state.get(target_key)!=event['target']:
                st.session_state[target_key]=event['target'];st.rerun()
        try:return point(event.get('point'))
        except ValueError:pass
    return point(center if center is not None else data['positions'][selected or source])


def calibrate_map(data,ident,key):
    from kalista_map_background import background
    backdrop=background(data,ident,uncalibrated=True)
    if not backdrop:return None
    event=_component(background=backdrop,actors=[],source='',center=None,radius=0,mode='calibrate',epoch=ident,key=key,default=None)
    if isinstance(event,dict) and event.get('epoch')==ident:
        try:
            pair=event.get('points')
            if isinstance(pair,list) and len(pair)==2:return [point(p) for p in pair]
        except ValueError:pass
    return None


def draw_wall(data,key):
    from kalista_obstacles import walls
    from kalista_map_background import background
    epoch='walls:'+str(data.get('map_revision',0))
    event=_component(background=background(data),actors=[],obstacles=walls(data),source='',center=None,radius=0,mode='wall',epoch=epoch,key=key,default=None)
    if isinstance(event,dict) and event.get('epoch')==epoch:
        pair=event.get('points')
        if isinstance(pair,list) and len(pair)==2:
            try:
                p=[point(x) for x in pair]
                if math.dist(*p)>1e-9:return p
            except ValueError:pass
    return None


def view_location(data,ident,key,*,public=False,character=None):
    from kalista_map_background import background
    from kalista_world import visible_objects

    backdrop=background(data,ident,uncalibrated=True,public=public)
    markers = visible_objects(data, ident, public=public, character=character)
    ratio = data["battle_maps"]["calibrations"].get(ident, {}).get("metres_per_pixel", 1.)
    for marker in markers:
        marker["position"] = [value/ratio for value in marker["position"]]
        if "second" in marker:
            marker["second"] = [value/ratio for value in marker["second"]]
    if backdrop:_component(background=backdrop,markers=markers,actors=[],source='',center=None,radius=0,mode='view',epoch='view:'+ident,key=key,default=None)
