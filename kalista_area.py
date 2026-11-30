"""Atomic area spell cast: one cost, independent hit and effect rolls per target."""
from copy import deepcopy
from kalista_map import validate_ability
import kalista_ability_runtime as runtime
from kalista_shapes import is_area,check_area_aim,shape_targets,area_label

@runtime.atomic
def cast_area_spell(data,spell,center,final_damage=None):
    import kalista_engine as e
    candidate=deepcopy(data)
    if candidate.get('distance_mode')!='meters':raise ValueError('Для области нужна карта в метрах')
    caster = e.participant(candidate, 'player')
    spell=next((s for s in caster['spells'] if s['id']==spell['id']),None)
    if not spell:raise ValueError('Заклинание изменилось')
    validate_ability(spell)
    if e.spell_action(spell)!='damage' or not is_area(spell):raise ValueError('Заклинание не является массовой атакой')
    e.check_action_limit(candidate,'player')
    e.check_spell_resources(caster, spell)
    if final_damage is not None:e.nonnegative_int(final_damage,'Итоговый урон')
    center=check_area_aim(candidate,'player',spell,center)
    tokens=shape_targets(candidate,'player',spell,center)
    if not tokens:raise ValueError('В области нет живых целей')
    dual,soul=e.spell_bonuses(caster,spell)
    amounts={token:e.spell_attack_raw(candidate,spell,token,dual,soul) for token in tokens}
    raw=max(amounts.values())
    empowered = e.spell_pepel_empowered(caster, spell, raw)
    for token in tokens:e.spell_damage_preview(caster,spell,e.participant(candidate,token),amounts[token],final_damage)
    e.spend_spell_with_events(candidate, caster, spell, soul=soul)
    runtime.emit(candidate, "spell_cast", **e.spell_event(candidate, spell, None))
    messages=[f"«{spell['name']}» · {area_label(spell)} · целей: {len(tokens)} · −{spell['mana']} MP"]
    counters=[]
    for token in tokens:
        target=e.participant(candidate,token)
        context = e.spell_event(candidate, spell, token)
        expires = runtime.before_attack(candidate, context)
        if (token == 'player' and target.get('ten_invis')) or (e.ranged_miss_chance(candidate,'player',spell,token) and e.random.random()<e.ranged_miss_chance(candidate,'player',spell,token)):
            runtime.emit(candidate, "miss", **context)
            messages.append(target['name']+': промах')
            counters.append((token, {'hp_loss':0}, context, expires, not (token == "player" and target.get("ten_invis"))))
            continue
        amount=amounts[token]
        critical = final_damage is None and e.random.random()<e.effective_crit_chance(caster)
        runtime.emit(candidate, "hit", **context)
        if critical:
            runtime.emit(candidate, "critical_hit", **context)
            amount=round(amount*1.5);messages.append(target['name']+': КРИТ ×1,5')
        result=e.spell_attack_apply(candidate,spell,token,amount,final_damage,context);messages.append(e.damage_message(target['name'],result))
        messages.extend(target['name']+': '+m for m in e.roll_spell_effects(candidate,spell,target,amount));counters.append((token, result, context, expires, True))
    if empowered:caster['pepel_empower']=False
    for token,result,context,attempt,deferred in counters:
        if token!='player' and caster['hp_current']>0:messages.extend(e.counterattack(candidate,'player',token,result))
        runtime.after_attack(candidate, context, attempt, deferred=deferred)
    if raw > 0:
        runtime.emit(candidate, "action_resolved", **e.spell_event(candidate, spell, None))
    e.record_turn_action(candidate,'player',spell['name'],', '.join(e.participant(candidate,t)['name'] for t in tokens),' · '.join(messages))
    if candidate['combat_active']:e.refresh_turn_order(candidate)
    data.clear();data.update(candidate)
    return messages
