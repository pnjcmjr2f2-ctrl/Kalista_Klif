"""Shared editor for registered character sheets."""
from pathlib import Path
from contextvars import ContextVar
from kalista_auth import require_character, session_identity
from kalista_characters import COMPANION_ID, HERO_ID, character_controller, equipment_owner, get_character
from kalista_shape_ui import edit_shape
from copy import deepcopy
from uuid import uuid4
from html import escape
import streamlit as st
from kalista_view import editing,player_view,show_comparison,gear_summary
import kalista_engine as e
from kalista_text import readable_rules
from kalista_storage import read_state,write_state,StaleState
from kalista_player_model import EQUIPMENT_SLOTS,ITEM_TYPES,STATS,BONUSES,sheet_snapshot,edit_player_sheet,use_player_item,gear_totals,sheet_actor

SECTIONS=['Обзор','Бой','Снаряжение','Инвентарь','Заклинания и способности','Характеристики','Квесты','Заметки','Биография','Кубики','Сцена']

def active_campaign_id():
    return st.session_state['_active_campaign'].campaign_id


_sheet_scope = ContextVar("sheet_scope", default=(COMPANION_ID, None, None, None))


def active_character(data):
    character_id = _sheet_scope.get()[0]
    return sheet_actor(data, campaign_id=active_campaign_id(), character_id=character_id)


def sheet_token(data):
    return get_character(data, _sheet_scope.get()[0]).combat_token


def _scope_prefix():
    character_id = _sheet_scope.get()[0]
    if character_id == COMPANION_ID:
        return ""
    return f"sheet:{active_campaign_id()}:{character_id}:"


def widget_key(key):
    return _scope_prefix() + key


def draft_widget_key(key):
    scoped = widget_key(key)
    if _scope_prefix():
        st.session_state.setdefault("_sheet_draft_widgets", {})[scoped] = _sheet_scope.get()[2]
    return scoped


def retain_sheet_widgets():
    # Preserve inactive sheet widget values across Streamlit's widget cleanup.
    campaign = active_campaign_id()
    creation_key = f"_character_creation:{campaign}"
    draft = st.session_state.get(creation_key)
    creating = st.session_state.get("party_create", False) and not st.session_state.get("_party_selected_id")
    character_id = (draft[0] if draft else None) if creating else st.session_state.get(
        "_party_selected_id", st.session_state.get("party_character"),
    )
    party_section = f"party_sheet_section:{campaign}:{character_id}"
    section_key = creation_key + ":section" if creating else party_section
    active_section = st.session_state.get(section_key, "Обзор")
    active_prefix = f"sheet:{campaign}:{character_id}:"
    keys = {key for key, section in st.session_state.get("_sheet_draft_widgets", {}).items()
            if not key.startswith(active_prefix) or section != active_section}
    keys.update(key for key in st.session_state if
                (key.startswith("party_sheet_section:") and key != section_key) or
                (not creating and key in (creation_key + ":section", creation_key + ":controller")))
    for key in keys:
        if key in st.session_state:
            st.session_state[key] = st.session_state[key]


def sheet_editing():
    return editing() or (_sheet_scope.get()[0] != COMPANION_ID and st.session_state.get("_role") == "gm")


def _authorize_sheet(data, character_id):
    if character_id == HERO_ID:
        raise ValueError("Лист Калисты открывается в её собственных разделах")
    require_character(data, session_identity(st.session_state), character_id)


def baseline(data,section):
    key=widget_key('_ps_baseline_'+section)
    if key not in st.session_state:
        st.session_state[key]=sheet_snapshot(data, section, campaign_id=active_campaign_id(),
                                             character_id=_sheet_scope.get()[0])
        st.session_state[key + ":revision"] = _sheet_scope.get()[3]
    return deepcopy(st.session_state[key])


def _clear_sheet_widgets():
    clear_character_widgets(_scope_prefix())


def clear_character_widgets(prefix):
    for key in list(st.session_state):
        if str(key).startswith((prefix+'ps_', prefix+'_ps_baseline_')):
            del st.session_state[key]
            st.session_state.get('_sheet_draft_widgets', {}).pop(key, None)


def persist(root,section,values,expected,item_id=None,*,target=None):
    character_id, draft, _, seen_revision = _sheet_scope.get()
    if st.session_state.get('_role') not in ('gm','player'):
        raise ValueError('Нужен вход в программу')
    if draft is not None:
        _authorize_sheet(draft, character_id)
        if item_id or section == "rest":
            raise ValueError("Это действие доступно после регистрации")
        candidate = edit_player_sheet(draft, section, values, expected,
                                      campaign_id=active_campaign_id(), character_id=character_id)
        draft.update(e.migrate_save(candidate))
        _clear_sheet_widgets()
        st.rerun()
    path=Path(root)/'kalista_save.json'
    campaign_id = active_campaign_id()
    for attempt in range(2):
        saved, revision = read_state(path)
        if saved is None and campaign_id is not None:
            raise ValueError("Сохранение кампании пустое")
        latest = e.migrate_save(saved if saved is not None else deepcopy(e.DEFAULT))
        _authorize_sheet(latest, character_id)
        is_custom_use = bool(item_id and any(
            row["id"] == item_id and "custom_item" in row
            for row in sheet_actor(latest, campaign_id=campaign_id, character_id=character_id)["sheet_profile"]["inventory"]))
        if is_custom_use or session_identity(st.session_state).role == "player":
            section_revision = st.session_state.get(widget_key("_ps_baseline_" + section) + ":revision", seen_revision)
            if section_revision is not None and section_revision != revision:
                raise ValueError("Игра обновилась; нажми «Обновить раздел» и повтори правку")
        if "economy" in latest and not item_id:
            if section == "inventory":
                inventory_before = sheet_snapshot(latest, "inventory", campaign_id=campaign_id, character_id=character_id)
                if values["currency"] != inventory_before["currency"]:
                    raise ValueError("Используйте журнал экономики для изменения валюты")
                if st.session_state["_role"] == "player" and values["items"] != inventory_before["items"]:
                    raise ValueError("Состав инвентаря меняется через торговлю и награды")
            if section == "equipment" and st.session_state["_role"] == "player":
                equipment_before = sheet_snapshot(latest, "equipment", campaign_id=campaign_id, character_id=character_id)
                without_worn = lambda rows: [{key: val for key, val in row.items() if key != "equipped"} for row in rows]
                if without_worn(values) != without_worn(equipment_before):
                    raise ValueError("Игрок может надевать и снимать имеющиеся предметы")
        if item_id:
            candidate = use_player_item(latest, item_id, expected, campaign_id=campaign_id,
                                        character_id=character_id, identity=session_identity(st.session_state), target=target)
        else:
            candidate = edit_player_sheet(latest, section, values, expected, campaign_id=campaign_id, character_id=character_id)
        candidate=e.migrate_save(candidate)
        if candidate['combat_active']: e.refresh_turn_order(candidate)
        name = get_character(candidate, character_id).name
        label = f'{name}: применён предмет' if item_id else f'{name}: лист, {section}'
        candidate['combat_log'].insert(0,label);candidate['combat_log']=candidate['combat_log'][:80]
        try:new_revision=write_state(path,candidate,revision,e.migrate_save)
        except StaleState:
            if attempt==0 and not is_custom_use:continue
            raise ValueError('Игра обновилась; повтори сохранение')
        if st.session_state['_role']=='gm':
            e.add_history(st.session_state.setdefault('_undo_history',[]),latest,candidate,label)
            st.session_state['data']=candidate;st.session_state['_committed_data']=deepcopy(candidate)
            st.session_state['_save_revision']=new_revision
        _clear_sheet_widgets()
        st.session_state['_ps_notice']='Сохранено'
        st.rerun()

def commit(root,section,values,expected,item_id=None,*,target=None):
    try:persist(root,section,values,expected,item_id,target=target)
    except (ValueError,TypeError,KeyError,OSError) as exc:st.error(str(exc))

def refresh_button(root):
    if st.button('Обновить раздел',key=widget_key('ps_refresh'),help='Загрузить актуальные данные и сбросить незаписанные поля.'):
        if st.session_state.get("_role") == "gm" and _sheet_scope.get()[1] is None:
            try:
                saved, revision = read_state(Path(root) / "kalista_save.json")
                if saved is not None:
                    latest = e.migrate_save(saved)
                    st.session_state.update(data=latest, _committed_data=deepcopy(latest), _save_revision=revision)
            except (ValueError, TypeError, KeyError, OSError) as exc:
                st.error(str(exc))
                return
        _clear_sheet_widgets()
        st.rerun()
    if st.session_state.get('_ps_notice'):st.success(st.session_state.pop('_ps_notice'))

def tiles(values):
    content=''.join(f'<div class="stat-tile"><span>{escape(str(k))}</span><strong>{escape(str(v))}</strong></div>' for k,v in values)
    st.markdown('<div class="stat-grid">'+content+'</div>',unsafe_allow_html=True)

def overview(data,root):
    a=active_character(data);p=a['sheet_profile']
    default_portrait = Path(__file__).resolve().parent / 'assets' / 'sheogarat-portrait.webp'
    portrait = p['portrait_url'] or (str(default_portrait) if _sheet_scope.get()[0] == COMPANION_ID and default_portrait.is_file() else '')
    if portrait:
        try:st.image(portrait,width=180)
        except Exception:st.caption('Портрет не загрузился')
    if a.get('mana_max'):st.progress(a['mana_current']/a['mana_max'],text=f"MP {a['mana_current']}/{a['mana_max']}")
    xp_goal=e.xp_needed(p['level'])
    if p['level']==e.MAX_LEVEL:
        st.progress(1.0,text='Уровень 1650 · достигнут потолок развития')
    elif p['xp_known'] and xp_goal and xp_goal>0:
        st.progress(min(1,p['xp']/xp_goal),text=f"Опыт уровня: {p['xp']} / {xp_goal} XP · до следующего уровня: {max(0,xp_goal-p['xp'])}")
    else:
        st.progress(0,text=f"Опыт: {p['xp']} XP · порог не задан" if p['xp_known'] else 'Опыт не заполнен · порог не задан')
    tiles([('Уровень',p['level']),('Атака',p['attack']),('Броня',a['armor']),('Сила заклинаний',f"+{a.get('spell_power',0)*100:g}%"),('Уклонение',f"{e.evasion_chance(a)*100:.1f}%"),('Шанс крита',f"{p['critical_chance']:.2f}%"),('Критический урон',p['critical_damage']),('Свободные очки',p['free_points'])])
    with st.expander('Сопротивления и эффекты'):
        tiles([(key,str(value)+'%') for key,value in a['resists'].items()])
        for effect in a['effects']:st.write(e.effect_lifetime(effect))
        if a.get('fear_immunity_turns',0):st.write('Иммунитет к страху и заморозке: до конца следующего личного хода')
    with st.expander('Отдых'):
        expected=baseline(data,'rest')
        st.caption('Восстановит твои HP и ману, снимет эффекты и обычные перезарядки. Заряды и способности с ручной перезарядкой восстанавливаются отдельно.')
        if st.button('Долгий отдых',key=widget_key('ps_long_rest'),disabled=data['combat_active'] or _sheet_scope.get()[1] is not None):commit(root,'rest',None,expected)

    if not sheet_editing():return
    with st.expander('HP и мана вручную'):
        expected=baseline(data,'resources')
        with st.form(widget_key('ps_resources')):
            hp=st.number_input('Текущие HP',min_value=0,max_value=a['hp_max'],value=min(a['hp'],a['hp_max']),key=draft_widget_key('ps_hp'))
            maximum=st.number_input('Максимум маны (0 — нет ресурса)',min_value=0,value=a.get('mana_max',0),key=draft_widget_key('ps_mmax'))
            current=st.number_input('Текущая мана',min_value=0,value=a.get('mana_current',0),key=draft_widget_key('ps_mp'))
            if st.form_submit_button('Сохранить ресурсы'):commit(root,'resources',dict(hp=hp,mana_current=current,mana_max=maximum,effects=expected['effects']),expected)
    with st.expander('Опыт и повышение уровня'):
        expected=baseline(data,'attributes')
        st.caption('Текущий опыт: '+(str(p['xp']) if p['xp_known'] else 'не заполнен в актуальном листе'))
        with st.form(widget_key('ps_xp_form')):
            xp=st.number_input('Опыт',min_value=0,value=p['xp'],key=draft_widget_key('ps_xp'))
            if st.form_submit_button('Сохранить опыт'):
                values=deepcopy(expected);values.update(xp=xp,xp_known=True);commit(root,'attributes',values,expected)
        if st.button('Повысить уровень · +4 свободных очка',key=widget_key('ps_level_up'),disabled=p['level']>=e.MAX_LEVEL):
            values=deepcopy(expected);values['xp']=max(0,values['xp']-e.xp_needed(values['level']));values['level']+=1;values['free_points']+=4;commit(root,'attributes',values,expected)

def custom_consumable(data, root, item, expected):
    from kalista_item_ui import render_consumable

    character_id, draft, _, _ = _sheet_scope.get()
    if draft is None:
        render_consumable(data, session_identity(st.session_state), character_id, item,
                          widget_key("ps_use_"+item["id"]),
                          lambda ident, target: commit(root, "inventory", None, expected, ident, target=target))


def inventory(data,root):
    p=active_character(data)['sheet_profile'];expected=baseline(data,'inventory')
    st.markdown("<div class='main-title' style='font-size:1.6rem'>Инвентарь</div>",unsafe_allow_html=True)
    if "economy" in data:
        st.caption("Кошелёк · " + " · ".join(f"{label}: {p['currency'][key]}" for key, label in
                   (("gold", "Золото"), ("silver", "Серебро"), ("copper", "Медь"))))
    else:
        with st.container(key=widget_key('inventory_money_player')):
            with st.form(widget_key('ps_money_form')):
                cols=st.columns(3)
                currency={key:cols[i].number_input(label,min_value=0,value=p['currency'][key],key=draft_widget_key('ps_money_'+key)) for i,(key,label) in enumerate((('gold','Золото'),('silver','Серебро'),('copper','Медь')))}
                if st.form_submit_button('Сохранить деньги'):commit(root,'inventory',dict(items=expected['items'],currency=currency),expected)
    for item in p['inventory']:
        with st.container(key=widget_key('inventory_row_player_'+item['id'])):
            cols=st.columns([3,1,1,1])
            cols[0].markdown('**'+escape(item['name'])+'** · '+escape(item['type']))
            cols[0].markdown(e.rarity_badge(item),unsafe_allow_html=True)
            cols[1].write('× '+str(item['qty']))
            if item['desc']:cols[0].caption(item['desc'])
            meta = item.get("custom_item")
            if meta:
                custom_consumable(data, root, item, expected)
            elif item['use']:
                cols[0].caption('Применение: '+{'heal':'лечение','mana':'восстановление маны','shield':'щит'}[item['use']['kind']]+' · '+str(item['use']['value']))
                if cols[2].button('Применить',key=widget_key('ps_use_'+item['id']),disabled=item['qty']<1 or item['use']['value']<=0 or _sheet_scope.get()[1] is not None):commit(root,'inventory',None,expected,item['id'])
            if not meta and cols[3].button('🗑',key=widget_key('ps_item_'+item['id']+'_delete'),help='Удалить предмет'):
                commit(root,'inventory',dict(items=[x for x in expected['items'] if x['id']!=item['id']],currency=expected['currency']),expected)
        if not meta:
            with st.expander('Изменить предмет · '+item['name']):item_form(data,root,item,expected)
    with st.expander('Добавить предмет',expanded=not p['inventory']):item_form(data,root,None,expected)


def item_form(data,root,item,expected):
    x=item or dict(id='new',name='',type='Предмет',qty=1,desc='',use=None);prefix='ps_item_'+x['id']
    with st.form(widget_key(prefix)):
        name=st.text_input('Название предмета',x['name'],key=draft_widget_key(prefix+'_name'))
        types=list(ITEM_TYPES)+( [x['type']] if x['type'] not in ITEM_TYPES else [])
        kind=st.selectbox('Тип',types,index=types.index(x['type']),key=draft_widget_key(prefix+'_type'))
        rarity=st.selectbox('Редкость',e.RARITIES,index=e.RARITIES.index(x.get('rarity','Обычный')),key=draft_widget_key(prefix+'_rarity'))
        qty=st.number_input('Количество',min_value=0,value=x['qty'],key=draft_widget_key(prefix+'_qty'))
        desc=st.text_area('Описание предмета',x['desc'],key=draft_widget_key(prefix+'_desc'))
        use=st.selectbox('При использовании',['Нет','Лечение','Мана','Щит'],index=['Нет','heal','mana','shield'].index(x['use']['kind'] if x['use'] else 'Нет'),key=draft_widget_key(prefix+'_use'))
        value=st.number_input('Сила применения',min_value=0,value=x['use']['value'] if x['use'] else 0,key=draft_widget_key(prefix+'_value'))
        if st.form_submit_button('Сохранить предмет' if item else 'Добавить предмет'):
            new=dict(id=x['id'] if item else uuid4().hex,name=name,type=kind,qty=qty,desc=desc,rarity=rarity,use=None if use=='Нет' else dict(kind={'Лечение':'heal','Мана':'mana','Щит':'shield'}[use],value=value))
            items=[new if old['id']==x['id'] else old for old in expected['items']] if item else expected['items']+[new]
            commit(root,'inventory',dict(items=items,currency=expected['currency']),expected)

def equipment(data,root):
    p=active_character(data)['sheet_profile'];expected=baseline(data,'equipment')
    st.markdown("<div class='main-title' style='font-size:1.6rem'>Экипировка</div>",unsafe_allow_html=True)
    st.caption('Бонусы надетых вещей участвуют в характеристиках. Снятые вещи остаются в резерве. Сопротивления указаны в процентах; итог не выше 95%.')
    from kalista_item_ui import describe_instance, show_sets

    show_sets(data, active_character(data))
    for slot in EQUIPMENT_SLOTS:
        items=[x for x in p['equipment'] if x['equipped'] and x['slot']==slot]
        if not items:
            with st.expander('▫️ '+slot+': —'):gear_form(root,None,expected,slot)
        for item in items:
            with st.container(border=True):
                st.caption(slot);gear_summary(item)
                if 'custom_item' in item:
                    describe_instance(data, item, p['level'])
                with st.expander('Изменить · '+item['name']):gear_form(root,item,expected)
    reserve=[x for x in p['equipment'] if not x['equipped'] or x['slot'] not in EQUIPMENT_SLOTS]
    if reserve:st.markdown('**Резерв и другие ячейки**')
    for item in reserve:
        with st.expander(('🔹 ' if item['equipped'] else '▫️ ')+item['name']):
            if not item['equipped']:show_comparison(data,item,sheet_token(data))
            if 'custom_item' in item:
                describe_instance(data, item, p['level'])
            gear_form(root,item,expected)
    with st.expander('Добавить снаряжение в резерв'):gear_form(root,None,expected,'Резерв')


def gear_form(root,item,expected,default_slot="Резерв"):
    x=item or dict(id='new_'+default_slot,slot=default_slot,name='',description='',bonuses={},equipped=default_slot!='Резерв');prefix='ps_gear_'+x['id']
    if "custom_item" in x:
        label = "Снять" if x["equipped"] else "Надеть"
        if st.button(label, key=widget_key(prefix+"_toggle"), disabled=_sheet_scope.get()[1] is not None):
            replacement = deepcopy(expected)
            for row in replacement:
                if row["id"] == x["id"]:
                    row["equipped"] = not x["equipped"]
                elif not x["equipped"] and row["slot"] == x["slot"]:
                    row["equipped"] = False
            commit(root, "equipment", replacement, expected)
        return
    with st.form(widget_key(prefix)):
        name=st.text_input('Название',x['name'],key=draft_widget_key(prefix+'_name'))
        slots=list(EQUIPMENT_SLOTS)+['Резерв']+([x['slot']] if x['slot'] not in EQUIPMENT_SLOTS and x['slot']!='Резерв' else [])
        slot=st.selectbox('Ячейка',slots,index=slots.index(x['slot']),key=draft_widget_key(prefix+'_slot'))
        rarity=st.selectbox('Редкость',e.RARITIES,index=e.RARITIES.index(x.get('rarity','Обычный')),key=draft_widget_key(prefix+'_rarity'))
        equipped=st.checkbox('Надето',x['equipped'],key=draft_widget_key(prefix+'_equipped'))
        desc=st.text_area('Описание / свойства',x['description'],key=draft_widget_key(prefix+'_desc'))
        st.caption('Введите только известные числовые бонусы. Особые свойства остаются в описании.')
        if x.get('growth'):st.caption(f"Это исходные бонусы на уровне {x['growth']['anchor_level']}. Текущие бонусы с ростом показаны в обычном просмотре.")
        bonuses={}
        columns=st.columns(4)
        for index,key in enumerate(BONUSES):
            value=x['bonuses'].get(key,0)
            numeric=float(value) if key in ('Атака','Сила заклинаний','Критический урон','Шанс крита') else int(value)
            label=key+' (%)' if key in e.ELEMENTS or key in ('Шанс крита','Сила заклинаний') else key
            bonuses[key]=columns[index%4].number_input(label,value=numeric,key=draft_widget_key(prefix+'_'+key))
        if st.form_submit_button('Сохранить снаряжение'):
            if equipped and slot in EQUIPMENT_SLOTS and any(old['equipped'] and old['slot']==slot and old['id']!=x['id'] for old in expected):
                st.error('Ячейка занята. Сначала сними текущий предмет или выбери другую ячейку.');return
            new=dict(id=x['id'] if item else uuid4().hex,slot=slot,name=name,description=desc,rarity=rarity,bonuses=bonuses,equipped=equipped)
            if x.get('growth'):new['growth']=deepcopy(x['growth'])
            values=[new if old['id']==x['id'] else old for old in expected] if item else expected+[new]
            commit(root,'equipment',values,expected)
    if item and st.button('Удалить снаряжение',key=widget_key(prefix+'_delete')):commit(root,'equipment',[old for old in expected if old['id']!=x['id']],expected)

def attributes(data,root):
    a=active_character(data);p=a['sheet_profile'];expected=baseline(data,'attributes')
    st.markdown("<div class='main-title' style='font-size:1.6rem'>Характеристики</div>",unsafe_allow_html=True)
    st.info(f"Свободные очки: **{p['free_points']}** · Уровень **{p['level']}**")
    gear=gear_totals(p, owner=equipment_owner(data, sheet_token(data)), data=data, actor=a)
    with st.expander('Характеристики',expanded=True):
        for stat in STATS:
            cols=st.columns([2,1,1,1,1])
            cols[0].write(f"**{stat}**")
            cols[1].write(f"База {p['base_stats'][stat]}")
            bonus=gear[stat]+p['stat_adjustments'][stat]
            cols[2].write(f"{bonus:+g}")
            cols[3].write(f"**{p['stats'][stat]}**")
            if cols[4].button('＋',key=widget_key('ps_plus_'+stat),disabled=p['free_points']<=0):
                values=deepcopy(expected);values['base_stats'][stat]+=1;values['free_points']-=1
                commit(root,'attributes',values,expected)
        st.markdown('**Производные**')
        c1,c2,c3=st.columns(3)
        c1.metric('Атака',p['attack']);c1.metric('Критический урон',p['critical_damage'])
        c2.metric('Уклонение',f"{e.evasion_chance(a)*100:.1f}%");c2.metric('Инициатива',a.get('initiative',0))
        c3.metric('Броня',a['armor']);c3.metric('Критический удар',f"{p['critical_chance']:.2f}%");c3.metric('Сила заклинаний',f"+{a.get('spell_power',0)*100:g}%")
    with st.expander('Сопротивления стихиям'):
        cols=st.columns(6)
        for index,element in enumerate(e.ELEMENTS):cols[index].metric(element,str(e.effective_defense(a,element))+'%')
    with st.expander('Пассивные способности (расовые и классовые)'):
        st.write(readable_rules(p['abilities']))
    with st.expander('Особые умения'):
        for action in a['actions']:
            if action.get('rule') not in ('eye','stance'):continue
            reason=a.get('eye_used',False) if action.get('rule')=='eye' else action.get('cooldown_left',0)>0
            status='⏳ сейчас недоступно' if reason else '🟢 доступно'
            st.markdown(f"**{action['name']}** — {status}")
            st.write(action['description'])
        st.caption('Применение — на странице «Бой», с учётом действий и текущего хода.')
    with st.expander('Вложить несколько очков'):
        with st.form(widget_key('ps_allocate')):
            stat=st.selectbox('Вложить в',STATS,key=draft_widget_key('ps_allocate_stat'));count=st.number_input('Очков',min_value=1,value=1,key=draft_widget_key('ps_allocate_count'))
            if st.form_submit_button('Вложить очки'):
                if count>expected['free_points']:st.error('Не хватает свободных очков')
                else:
                    values=deepcopy(expected);values['base_stats'][stat]+=count;values['free_points']-=count;commit(root,'attributes',values,expected)
    with st.expander('Ручная правка характеристик'):
        with st.form(widget_key('ps_attributes')):
            base={key:st.number_input('Базовая: '+key,min_value=0,value=p['base_stats'][key],key=draft_widget_key('ps_base_'+key)) for key in STATS}
            level=st.number_input('Уровень',min_value=1,max_value=e.MAX_LEVEL,value=p['level'],key=draft_widget_key('ps_level'));points=st.number_input('Свободные очки',min_value=0,value=p['free_points'],key=draft_widget_key('ps_points'))
            adjust={key:st.number_input('Ручная поправка: '+label,value=float(p['formula_adjustments'][key]),key=draft_widget_key('ps_adjust_'+key)) for key,label in (('hp','максимум HP'),('armor','броня'),('attack','атака'),('critical_damage','критический урон'),('critical_chance','шанс крита'))}
            resist={key:st.number_input('Базовое сопротивление: '+key,value=int(p['resist_adjustments'][key]),key=draft_widget_key('ps_resist_'+key)) for key in a['resists']}
            if st.form_submit_button('Сохранить характеристики'):
                values=deepcopy(expected);values.update(base_stats=base,level=level,free_points=points,formula_adjustments=adjust,resist_adjustments=resist);commit(root,'attributes',values,expected)
    st.caption('HP = уровень×20 + выносливость×10; броня = 10 + выносливость×5 + бонусы надетых вещей; атака = бонус атаки оружия×(1 + сила/500). Крит = атака×2 + бонус; шанс = 5 + ловкость×0,05 + бонус, максимум 95%. Ручные поправки сохраняются.')

def quests(data,root):
    expected=baseline(data,'quests')
    for quest in active_character(data)['sheet_profile']['quests']:
        with st.expander(quest['name']+' · '+quest['status']):
            from kalista_quest_ui import show_quest
            show_quest(quest)
            quest_form(root,quest,expected)
    with st.expander('Добавить квест',expanded=not expected):quest_form(root,None,expected)

def quest_form(root,item,expected):
    x=item or dict(id='new',name='',desc='',reward='',status='Активен');prefix='ps_quest_'+x['id']
    with st.form(widget_key(prefix)):
        name=st.text_input('Название квеста',x['name'],key=draft_widget_key(prefix+'_name'));desc=st.text_area('Задачи и заметки',x['desc'],key=draft_widget_key(prefix+'_desc'))
        from kalista_quests import STATUSES,reward
        rewards=st.text_area('Награда за квест',reward(x),key=draft_widget_key(prefix+'_reward'))
        status=st.selectbox('Статус квеста',STATUSES,index=STATUSES.index(x['status']),key=draft_widget_key(prefix+'_status'))
        if st.form_submit_button('Сохранить квест'):
            new=deepcopy(x);new.update(id=x['id'] if item else uuid4().hex,name=name,desc=desc,status=status)
            if rewards!=reward(x):new['reward']=rewards
            commit(root,'quests',[new if old['id']==x['id'] else old for old in expected] if item else expected+[new],expected)
    if item and st.button('Удалить квест',key=widget_key(prefix+'_delete')):commit(root,'quests',[q for q in expected if q['id']!=x['id']],expected)

def biography(data,root):
    ally = active_character(data)
    p=ally['sheet_profile'];expected=baseline(data,'identity')
    if p['biography']:st.markdown(p['biography'])
    with st.form(widget_key('ps_identity')):
        values=dict(name=st.text_input('Имя',ally['name'],key=draft_widget_key('ps_name')),race=st.text_input('Раса',p['race'],key=draft_widget_key('ps_race')),klass=st.text_input('Класс',p['class'],key=draft_widget_key('ps_class')),portrait_url=st.text_input('URL портрета',p['portrait_url'],key=draft_widget_key('ps_portrait')),biography=st.text_area('Биография',p['biography'],height=220,key=draft_widget_key('ps_biography')))
        if st.form_submit_button('Сохранить персонажа'):commit(root,'identity',values,expected)

def abilities(data,root):
    ally = active_character(data)
    expected=baseline(data,'actions');actions=[a for a in ally['actions'] if a.get('rule') not in ('move_close','move_far','move_point')]
    st.markdown("<div class='main-title' style='font-size:1.6rem'>Заклинания и способности</div>",unsafe_allow_html=True)
    st.caption('Перезарядка указана в личных ходах. 0 — без перезарядки. Применение — на странице «Бой».')
    for action in actions:
        with st.expander(f"{action['name']} · {e.reach_label(action)} (КД {action['cooldown']})"):
            st.write(action['description'])
            st.caption(f"Мана {action['mana_cost']} · КД {action['cooldown_left']}/{action['cooldown']} · Заряды {action['charges_left']}/{action['charges_max']}")
            with st.expander('Изменить способность'):
                action_form(root,action,expected)
            if st.button('Ручная перезарядка способности',key=widget_key('ps_recharge_'+action['id'])):
                values=deepcopy(expected);new=next(a for a in values if a['id']==action['id'])
                new.update(cooldown_left=0,spent=False,charges_left=new['charges_max']);commit(root,'actions',values,expected)
    with st.expander('Расовые и классовые свойства'):
        st.write(readable_rules(ally['sheet_profile']['abilities']))
    with st.expander('Добавить способность'):
        action_form(root,None,expected)


def action_form(root,action,expected,*,save_actions=None,key_prefix=""):
    x=action or e.action_template('');prefix=key_prefix+'ps_action_'+(x['id'] if action else 'new')

    def save(values):
        if save_actions is None:
            commit(root, 'actions', values, expected)
        else:
            save_actions(values)
    with st.form(widget_key(prefix)):
        editor_tabs=st.tabs(['Основное', 'Эффекты', 'Дополнительно', 'Правила'])
        with editor_tabs[0]:
            name=st.text_input('Название способности',x['name'],key=draft_widget_key(prefix+'_name'))
            types=['damage','heal','shield','note'];kind=st.selectbox('Действие',types,index=types.index(x['kind']),format_func=lambda v:dict(damage='Урон',heal='Лечение',shield='Щит',note='Статус')[v],key=draft_widget_key(prefix+'_kind'))
            amount=st.number_input('Базовая величина',min_value=0,value=x['amount'],key=draft_widget_key(prefix+'_amount'));shared=st.checkbox('Использовать атаку из характеристик',x['shared_attack'],key=draft_widget_key(prefix+'_shared'))
            dtype=st.selectbox('Тип урона',e.DAMAGE_TYPES,index=e.DAMAGE_TYPES.index(x['damage_type']),key=draft_widget_key(prefix+'_dtype'))
            reach=st.selectbox('Дальность атаки',['Ближняя','Дальняя','Любая'],index=['Ближняя','Дальняя','Любая'].index(x.get('reach','Ближняя')),format_func=lambda v:e.reach_label({'reach':v}),key=draft_widget_key(prefix+'_reach'))
            range_m=st.number_input('Дальность в метрах (0 — не задана)',min_value=0.,value=float(x.get('range_m') or 0),key=draft_widget_key(prefix+'_range_m')) or None
            radius=st.number_input('Радиус массовой атаки (м; 0 — без области)',min_value=0.,value=float(x.get('area_radius_m',0)),key=draft_widget_key(prefix+'_radius'))
            shape_settings=edit_shape(x,widget_key(prefix+'_area'))
            mana=st.number_input('Стоимость маны',min_value=0,value=x['mana_cost'],key=draft_widget_key(prefix+'_mana'));cooldown=st.number_input('Перезарядка (личные ходы)',min_value=0,value=x['cooldown'],key=draft_widget_key(prefix+'_cd'))
            hits=st.number_input('Попаданий',min_value=1,max_value=10,value=x['hits'],key=draft_widget_key(prefix+'_hits'))
        with editor_tabs[1]:
            effect=st.selectbox('Дополнительный эффект',list(e.EFFECT_KINDS),index=list(e.EFFECT_KINDS).index(x['effect_kind']),format_func=lambda v:e.EFFECT_KINDS[v],key=draft_widget_key(prefix+'_effect'))
            effect_value=st.number_input('Величина эффекта',value=x['effect_value'],key=draft_widget_key(prefix+'_ev'));duration=st.number_input('Длительность: раунды или срабатывания (0 — бессрочно)',min_value=0,value=x['duration'],key=draft_widget_key(prefix+'_dur'))
            element=st.selectbox('Стихия эффекта',e.ELEMENTS,index=e.ELEMENTS.index(x['effect_element']),key=draft_widget_key(prefix+'_element'))
            stacks=st.number_input('Максимум наложений',min_value=1,max_value=20,value=x['max_stacks'],key=draft_widget_key(prefix+'_stacks'))
        with editor_tabs[2]:
            charges=st.number_input('Максимум зарядов (0 — без ограничения)',min_value=0,value=x['charges_max'],key=draft_widget_key(prefix+'_charges'))
            left=st.number_input('Осталось зарядов',min_value=0,value=x['charges_left'],key=draft_widget_key(prefix+'_left'))
            penetration=st.number_input('Вычесть из брони',min_value=0,value=x.get('armor_penetration',0),key=draft_widget_key(prefix+'_penetration'))
            dice=st.number_input('Дополнительных кубиков',min_value=0,max_value=10,value=x.get('extra_dice_count',0),key=draft_widget_key(prefix+'_dice'));sides=st.number_input('Граней кубика',min_value=0,max_value=1000,value=x.get('extra_dice_sides',0),key=draft_widget_key(prefix+'_sides'))
            reaction=st.checkbox('Реакция вне своего хода',x.get('reaction',False),key=draft_widget_key(prefix+'_reaction'));manual=st.checkbox('Ручная перезарядка после применения',x['manual_recharge'],key=draft_widget_key(prefix+'_manual'))
        with editor_tabs[3]:
            desc=st.text_area('Правила и описание',x['description'],key=draft_widget_key(prefix+'_desc'));ready=st.checkbox('Правила и числа согласованы с ведущим',not x['needs_setup'],key=draft_widget_key(prefix+'_ready'))
        if st.form_submit_button('Сохранить способность'):
            new=deepcopy(x);new.update(name=name,kind=kind,amount=amount,shared_attack=shared,damage_type=dtype,reach=reach,mana_cost=mana,cooldown=cooldown,hits=hits,effect_kind=effect,effect_value=effect_value,duration=duration,effect_element=element,max_stacks=stacks,charges_max=charges,charges_left=left,armor_penetration=penetration,extra_dice_count=dice,extra_dice_sides=sides,reaction=reaction,manual_recharge=manual,description=desc,needs_setup=not ready,range_m=range_m,area_radius_m=radius,**shape_settings)
            values=[new if old['id']==x['id'] else old for old in expected] if action else expected+[new]
            save(values)
    if action and st.button('Удалить способность',key=widget_key(prefix+'_delete')):
        save([old for old in expected if old['id'] != x['id']])

def render_section(section,data,root,*,character_id=COMPANION_ID,draft=False,revision=None):
    _authorize_sheet(data, character_id)
    scope = _sheet_scope.set((character_id, data if draft else None, section, revision))
    try:
        _render_section(section, data, root)
    finally:
        _sheet_scope.reset(scope)


def _render_section(section,data,root):
    ally = active_character(data)
    if not ally.get('sheet_profile'):st.info('Ведущему нужно загрузить лист персонажа в «Отряде».');return
    refresh_button(root)
    if section=='Заклинания и способности' and _sheet_scope.get()[0] == COMPANION_ID:
        from kalista_skills import render as render_skill_progress
        render_skill_progress(data, 'ally', root/'kalista_save.json', campaign_id=active_campaign_id())
    if not sheet_editing() and player_view(section,data,root,commit, token=sheet_token(data), snapshot=baseline, widget_key=widget_key):return
    if section=='Обзор':overview(data,root)
    elif section=='Снаряжение':equipment(data,root)
    elif section=='Инвентарь':inventory(data,root)
    elif section=='Характеристики':attributes(data,root)
    elif section=='Заклинания и способности':abilities(data,root)
    elif section=='Квесты':quests(data,root)
    elif section=='Биография':biography(data,root)
    elif section=='Заметки':
        expected=baseline(data,'notes')
        with st.form(widget_key('ps_notes_form')):
            notes=st.text_area('Мои заметки',ally['sheet_profile']['notes'],height=300,key=draft_widget_key('ps_notes'))
            if st.form_submit_button('Сохранить заметки'):commit(root,'notes',notes,expected)
    elif section=='Кубики':
        count=st.number_input('Количество кубиков',min_value=1,max_value=100,value=1,key=draft_widget_key('ps_roll_count'));sides=st.selectbox('Кубик',[4,6,8,10,12,20,100],index=5,key=draft_widget_key('ps_roll_sides'));mod=st.number_input('Модификатор',value=0,key=draft_widget_key('ps_roll_mod'))
        if st.button('Бросить',key=widget_key('ps_roll')):
            rolls=[e.random.randint(1,sides) for _ in range(count)];st.session_state[widget_key('_ps_roll_result')]=f"{rolls} + {mod} = {sum(rolls)+mod}"
        if st.session_state.get(widget_key('_ps_roll_result')):st.info(st.session_state[widget_key('_ps_roll_result')])
