"""Ownership of known schema-32 root keys. Unlisted keys stay in the root."""

KALISTA_ROOT_FIELDS = {
    # DEFAULT, character recalc and progression, plus fields applied per combatant.
    "character": frozenset("""
        name race class portrait_url notes description level xp xp_goal xp_to_next free_points
        xp_curve_version xp_known legacy_xp legacy_xp_known skill_points skill_ranks
        base_stats equip_bonuses equip_spell_power stat_adjustments resist_adjustments
        armor armor_adjustment phys_attack attack_adjustment resists element_defense_mode
        initiative control_resist evasion_chance fear_power ritual_bonus
        crit_chance critical_chance critical_multiplier spell_power heal_amount action_limit
        hp_current hp_max mana_current mana_max mana_regen mana_reserve_armed mana_reserve_ticks
        effects dots status_effects fear_immunity_turns
        actions spells passives inventory equipment equipment_reserve gold silver copper rarities_initialized
        quests pepel ten last_school pepel_empower ten_invis ten_invis_turn_starts_left
        ten_resist_boost soul_flame_boost crit_boost_active player_turns_started
        defensive_stance eye_damage_boost eye_used movement_used
    """.split()),
    # Shared turn state and rewards still being settled for this battle.
    "battle": frozenset("""
        enemies next_enemy_id defeated_enemies combat_active combat_log round current_turn
        turn_order turn_serial turn_actions recent_actions player_requests positions
        distance_mode distances initiative_overrides turn_excluded battle_rewards
    """.split()),
    # Save metadata, roster, scenes/maps and results that survive the battle.
    "campaign": frozenset("""
        schema_version character_registry ally scenes npcs active_scene_id gm_notes
        battle_maps map_revision last_battle_reward loot_batches loot_settings
    """.split()),
    # DEFAULT declares these legacy fields without a confirmed owning operation.
    "unclassified": frozenset("buffs debuffs concentration".split()),
}
