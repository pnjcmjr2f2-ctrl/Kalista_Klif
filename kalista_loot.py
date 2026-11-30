"""Seeded procedural loot proposals; explicit assignment, no auto-equipping."""
from copy import deepcopy
from random import Random
from uuid import uuid5,NAMESPACE_URL
import math
from kalista_rarity import RARITIES,validate_rarity

DEFAULT_CHANCES={'Обычный':25,'Элитный':50,'Босс':100}
WEIGHTS={'Обычный':[70,22,6,1.8,.2],'Элитный':[45,35,15,4.5,.5],'Босс':[10,30,40,18,2]}
SLOTS=[('Шлем','Шлем'),('Перчатки','Перчатки'),('Нагрудник','Кираса'),('Штаны','Поножи'),('Сапоги','Сапоги')]


def settings(data):
    result=deepcopy(data.get('loot_settings',dict(chances=DEFAULT_CHANCES,weights=WEIGHTS)))
    for kind in DEFAULT_CHANCES:
        chance=result['chances'][kind];weights=result['weights'][kind]
        if not isinstance(chance,(int,float)) or isinstance(chance,bool) or not math.isfinite(chance) or not 0<=chance<=100:raise ValueError('Шанс добычи должен быть от 0 до 100%')
        if len(weights)!=5 or any(not isinstance(w,(int,float)) or isinstance(w,bool) or not math.isfinite(w) or w<0 for w in weights) or sum(weights)<=0:raise ValueError('Неверные веса редкости')
    return result


def generate_item(rng,level,rarity,identifier):
    factor=[1,1.2,1.5,1.9,2.4][RARITIES.index(rarity)]
    category=rng.choice(['Расходник','Реагент','Броня','Оружие'])
    item=dict(id=identifier,name='',type=category,rarity=rarity,qty=1,desc='',use=None)
    if category=='Расходник':
        kind=rng.choice(['heal','mana']);value=round((30+level*8)*factor)
        item.update(name='Зелье '+('лечения' if kind=='heal' else 'маны'),use=dict(kind=kind,value=value),desc=f'Восстанавливает {value} '+('HP' if kind=='heal' else 'MP')+'.')
    elif category=='Реагент':
        item.update(name=rng.choice(['Кристаллический осколок','Прах зачарования','Сгусток эссенции']),qty=rng.randint(1,3),desc='Материал для ремесла и ритуалов. Конкретное применение определяет ведущий.')
    else:
        suffix=rng.choice(['стража','странника','хранителя','ветерана'])
        if category=='Броня':
            slot,noun=rng.choice(SLOTS);armor=round((10+level*2 if slot=='Нагрудник' else 5+level*.4)*factor)
            ally={'Броня':armor};root={'armor':armor}
            item['name']=noun+' '+suffix
        else:
            weapon=rng.choice(['Меч','Посох']);slot='Оружие 1';attack=round((10+level*3)*factor)
            ally={'Атака':attack};root={'attack':attack}
            if weapon=='Посох':
                intel=max(1,round((1+level/10)*factor));ally['Интеллект']=intel;root['int']=intel
                power=max(1,round((2+level/10)*factor));ally['Сила заклинаний']=power;root['spell_power']=power
            item['name']=weapon+' '+suffix
        item['gear']=dict(slot=slot,ally_bonuses=ally,root_bonuses=root)
        item['desc']='; '.join(f'{k}: +{v}' for k,v in ally.items())+'. Сгенерированный предмет; ведущий может скорректировать свойства до выдачи.'
    return item


def roll_battle_loot(data,state,fallen):
    batches=data.setdefault('loot_batches',[])
    if any(b['battle_id']==state['id'] for b in batches):return
    config=state.get('loot_settings',settings(data));party=state['party'];cap=max((p['level'] for p in party),default=1)+5
    items=[]
    for enemy in fallen:
        if not isinstance(enemy.get('level'),int) or enemy['level']<1:continue
        rng=Random(state['id']+':'+str(enemy['id']))
        kind='Босс' if enemy.get('is_boss') else 'Элитный' if enemy.get('is_elite') else 'Обычный'
        if rng.random()*100>=config['chances'][kind]:continue
        rarity=rng.choices(RARITIES,weights=config['weights'][kind],k=1)[0]
        level=min(enemy['level'],cap)
        identifier=uuid5(NAMESPACE_URL,state['id']+':loot:'+str(enemy['id'])).hex
        item=generate_item(rng,level,rarity,identifier)
        items.append(dict(id=identifier,enemy=enemy['name'],item=item,recipient='',discarded=False))
    batches.append(dict(battle_id=state['id'],items=items))


def _prepare_gear(item, owner, level, *, root=False):
    from kalista_growth import ensure_growth

    validate_rarity(item)
    if root:
        power = item.setdefault('spell_power', 0)
        if isinstance(power, bool) or not isinstance(power, (int, float)) or not math.isfinite(power):
            raise ValueError('Неверная сила заклинаний предмета')
    ensure_growth(item, owner, level, root)


def assign_loot(data,loot_id,recipient,changes=None):
    from kalista_characters import character_bindings, equipment_owner
    from kalista_engine import DEFAULT, participant, validate_item_use, validate_tree
    from kalista_player_model import ensure_player_sheet
    candidate=deepcopy(data)
    record=next((r for b in candidate.get('loot_batches',[]) for r in b['items'] if r['id']==loot_id),None)
    if not record or record['recipient'] or record['discarded']:raise ValueError('Добыча уже выдана или больше недоступна')
    if recipient != 'discard' and recipient not in character_bindings(candidate):raise ValueError('Неверный получатель')
    if recipient=='discard':record['discarded']=True
    else:
        item=deepcopy(changes or record['item']);validate_rarity(item)
        if not isinstance(item['qty'],int) or isinstance(item['qty'],bool) or not 1<=item['qty']<=100 or not item['name'].strip():raise ValueError('Укажи название и положительное количество')
        item['name']=item['name'].strip();gear=item.get('gear')
        character = participant(candidate, recipient)
        item_owner = equipment_owner(candidate, recipient)
        if recipient != 'player':
            profile = character.get('sheet_profile')
            if not profile:
                raise ValueError('Лист персонажа не загружен')
        if gear:
            for index in range(item['qty']):
                piece = dict(id=record['id']+':'+str(index), name=item['name'], slot=gear['slot'],
                             description=item['desc'], rarity=item['rarity'])
                if recipient != 'player':
                    piece.update(bonuses=deepcopy(gear['ally_bonuses']), equipped=False)
                    _prepare_gear(piece, item_owner, profile['level'])
                    profile['equipment'].append(piece)
                else:
                    piece.update(deepcopy(gear['root_bonuses']))
                    _prepare_gear(piece, recipient, character['level'], root=True)
                    character.setdefault('equipment_reserve', []).append(piece)
        else:
            copy = {k: deepcopy(item[k]) for k in ('name', 'type', 'qty', 'desc', 'rarity', 'use')}
            if recipient != 'player':
                copy['id'] = record['id']
                profile['inventory'].append(copy)
            else:
                validate_tree(copy, DEFAULT['inventory'][0], 'предмет')
                validate_item_use(copy['use'])
                character['inventory'].append(copy)
        if recipient != 'player':
            ensure_player_sheet(character, owner=item_owner, data=candidate)
        record['item']=item;record['recipient']=recipient
    data.clear()
    data.update(candidate)


def _reserve_displaced(reserve, old, slot, replacement_id):
    if not old.get("name"):
        return
    if "custom_item" in old:
        old["equipped"] = False
    else:
        old.update(id=old.get("id") or uuid5(NAMESPACE_URL, replacement_id+':old:'+old["name"]).hex,
                   slot=slot)
    reserve.append(old)


def move_root_gear(character, item, slot, equipped):
    """Move a catalogue instance itself between Kalista's slot and reserve."""
    reserve = character.setdefault("equipment_reserve", [])
    current = character["equipment"][slot]
    if equipped:
        if current is item:
            return
        reserve.remove(item)
        _reserve_displaced(reserve, current, slot, item["id"])
        item["equipped"] = True
        character["equipment"][slot] = item
    elif current is item:
        item["equipped"] = False
        reserve.append(item)
        character["equipment"][slot] = {"name": "", "rarity": "Обычный"}


def equip_root_reserve(data,item_id):
    from kalista_engine import DEFAULT, kalista_dot_damage, participant, recalc, validate_tree

    candidate = deepcopy(data)
    character = participant(candidate, 'player')
    reserve = character.setdefault('equipment_reserve', [])
    item=next((x for x in reserve if x['id']==item_id),None)
    if not item:raise ValueError('Предмет уже надет или отсутствует')
    slot=item['slot'];slot='Оружие 1 (посох)' if slot=='Оружие 1' else slot
    if slot not in character['equipment']:raise ValueError('Неизвестная ячейка')
    if "custom_item" in item:
        raise ValueError("Используйте операцию экипировки каталога")
    old = character["equipment"][slot]
    if "custom_item" in old and data["combat_active"]:
        raise ValueError("Пользовательскую экипировку можно менять вне боя")
    reserve.remove(item)
    _reserve_displaced(reserve, old, slot, item_id)
    equipment = {key: 0 for key in ('armor','attack','int','wis','spi','fire','dark','earth','water','air','light')}
    equipment.update({k:deepcopy(v) for k,v in item.items() if k not in ('id','slot')})
    validate_tree(equipment, DEFAULT['equipment'].get(slot, {}), 'экипировка')
    _prepare_gear(equipment, 'player', character['level'], root=True)
    character['equipment'][slot] = equipment
    if "custom_item" in old:
        from kalista_items import sync_equipment

        sync_equipment(candidate, 'player')
    recalc(candidate)
    for spell in character['spells']:
        dot = spell.get('dot')
        if dot and dot.get('name') in ('Горение', 'Проклятие'):
            dot['damage'] = kalista_dot_damage(character, 'burn' if dot['name'] == 'Горение' else 'curse')
    data.clear()
    data.update(candidate)
