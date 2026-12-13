-- REFramework autorun script for offline Fighting Ground training and local VS.
-- Positions and HP fields follow https://github.com/Wael3rd/SF6_Tools
local player_field
local team_field
local input_field
local fighters = {}
local block_count = {0, 0}
local blocking = {false, false}
local blocked_move = {-1, -1}
local session = os.time()
local previous_hp = {}
local lost = {0, 0}
local round_serial = 0
local saw_ko = false
local tick = 0
local previous_status
local filename = "mai_telemetry.json"
local recording, capture_file, capture_name = false, nil, nil
local capture_count, f9_down = 0, false
local capture_message = "F9: record training or replay playback"

local function stop_capture()
    recording = false
    if capture_file then
        local ok, err = capture_file:close()
        capture_file = nil
        capture_message = ok and string.format("Saved %d samples: %s", capture_count, capture_name)
                             or ("Closing capture failed: " .. tostring(err))
    else
        capture_message = "Stopped without battle samples"
    end
end

local function toggle_capture()
    if recording then
        stop_capture()
    else
        recording, capture_count, capture_name = true, 0, nil
        capture_message = "Armed: waiting for training or replay playback"
    end
end

local function append_capture(mode, pause_bits, players)
    if not capture_file then
        capture_name = string.format("mai_match_%s_%d.jsonl", os.date("%Y%m%d_%H%M%S"), tick)
        capture_file = assert(io.open(capture_name, "a"))
    end
    local line = json.dump_string({version=1, session=session, frame=tick, mode=mode,
        pause_bits=pause_bits, p1=players[1], p2=players[2]}, -1)
    assert(line and line ~= "", "Could not serialize match sample")
    assert(capture_file:write(line, "\n"))
    capture_count = capture_count + 1
    if capture_count == 1 or capture_count % 60 == 0 then
        assert(capture_file:flush())
        capture_message = string.format("Recording %s (mode %d, %d samples)", capture_name, mode, capture_count)
    end
end

re.on_draw_ui(function()
    if imgui.button(recording and "Stop Mai match capture (F9)" or "Start Mai match capture (F9)") then
        toggle_capture()
    end
    imgui.text(capture_message)
end)
re.on_script_reset(stop_capture)

local mediator = sdk.find_type_definition("app.FBattleMediator")
local function roster(obj)
    local array = obj and obj:get_field("PlayerType")
    if not array or array:call("get_Length") < 2 then return end
    for i = 0, 1 do
        local item = array:call("GetValue", i)
        if item then fighters[i] = item:get_field("value__") end
    end
end
if mediator and mediator:get_method("UpdateGameInfo") then
    sdk.hook(mediator:get_method("UpdateGameInfo"), function(args)
        pcall(roster, sdk.to_managed_object(args[2]))
    end, nil)
end

local function fighter(p, team, i)
    local params = p.mpActParam
    local part = params and params.ActionPart
    local engine = part and part._Engine
    local frame = engine and engine:get_ActionFrame()
    local margin = engine and engine:get_MarginFrame()
    local length = engine and engine:get_ActionFrameNum()
    local style = fighters[i] == 28 and p.mStyleNo or nil
    return {id = fighters[i] or -1, move = engine and engine:get_ActionID() or -1,
            flame_style = style, hitstun = p.damage_time, blockstun = p.guard_time,
            throw_invuln = p.catch_muteki, move_frame = frame and math.floor(frame.v / 65536),
            margin = margin and math.floor(margin.v / 65536),
            length = length and math.floor(length.v / 65536),
            x = p.pos.x.v / 6553600, y = p.pos.y.v / 6553600,
            drive = p.focus_new / 10000, sa = team.mSuperGauge / 10000,
            hp = p.vital_new / p.vital_max, life = p.vital_new, max_life = p.vital_max, combo = p.combo_cnt,
            stop = p.hit_stop, damage_type = p.damage_type}
end

local function player_input(slot)
    local input = input_field and input_field:get_data(nil)
    local info = input and input.StorageData.Info[slot]
    return info and info._InputNew.u32
end

local function full_invuln(p)
    return p.muteki_time
end

-- Use the battle HUD's rule, the same source as REFramework's SF6Utility.
local function game_mode()
    local gui = sdk.get_managed_singleton("app.GuiManager")
    local hud = gui and gui:get_field("<Hud>k__BackingField")
    local managers = hud and hud:get_field("mHudManagerList")
    if not managers then return nil end
    for _, manager in pairs(managers:get_elements()) do
        if manager and manager:get_type_definition():get_full_name() == "app.BattleHudManager" then
            local desc = manager:get_field("<BattleDesc>k__BackingField")
            local rule = desc and desc:get_field("Rule")
            return rule and rule:get_field("GameMode")
        end
    end
end

local function snapshot()
    local mode = game_mode()
    local offline = mode == 2 or mode == 3 or mode == 4
    local capture = recording and (mode == 2 or mode == 24)
    if not offline and not capture then
        return {status = "outside_training", mode = mode or -1, version = 3}
    end
    local pause = sdk.get_managed_singleton("app.PauseManager")
    local bits = pause and pause:get_field("_CurrentPauseTypeBit")
    if offline and bits ~= 64 and bits ~= 2112 then return {status = "paused", bits = bits or -1, mode = mode} end

    if not player_field then
        local battle = sdk.find_type_definition("gBattle")
        player_field = battle and battle:get_field("Player")
        team_field = battle and battle:get_field("Team")
        input_field = battle and battle:get_field("Input")
    end
    local players = player_field and player_field:get_data(nil)
    local slots = players and players.mcPlayer
    if not slots or not slots[0] or not slots[1] then return {status = "waiting_players"} end
    local a, b = slots[0], slots[1]
    if a.vital_max <= 0 or b.vital_max <= 0 then return {status = "waiting_players"} end
    local teams = team_field and team_field:get_data(nil)
    if not teams or not teams.mcTeam then return {status = "waiting_players"} end
    local f = {fighter(a, teams.mcTeam[0], 0), fighter(b, teams.mcTeam[1], 1)}
    for i = 1, 2 do
        local ok_input, bits = pcall(player_input, i - 1)
        if ok_input then f[i].input_bits = bits end
        local ok_invuln, invuln = pcall(full_invuln, slots[i - 1])
        if ok_invuln then f[i].full_invuln = invuln end
        if f[i].damage_type == 34 then
            local ok_trade, trade = pcall(function() return slots[i - 1]:get_field("trade_dm_flag") end)
            if ok_trade then f[i].perfect_contact = tostring(trade) == "true" end
        end
    end
    if capture then
        local ok, err = pcall(append_capture, mode, bits, f)
        if not ok then
            stop_capture()
            capture_message = "Match capture failed: " .. tostring(err)
            log.error(capture_message)
        end
    end
    if not offline then return {status = "outside_training", mode = mode, version = 3} end
    if saw_ko and f[1].hp == 1 and f[2].hp == 1 then
        round_serial = round_serial + 1
        saw_ko = false
    end
    if f[1].life == 0 or f[2].life == 0 then saw_ko = true end
    for i = 1, 2 do
        if previous_hp[i] then lost[i] = lost[i] + math.max(0, previous_hp[i] - f[i].life) end
        previous_hp[i], f[i].lost = f[i].life, lost[i]
        local guard = f[i].damage_type == 30 and f[i].stop > 0
        if guard and not blocking[i] then
            block_count[i] = block_count[i] + 1
            blocked_move[i] = f[3-i].move
        end
        blocking[i] = guard
        f[i].blocks, f[i].blocked_move = block_count[i], blocked_move[i]
    end
    return {status = "ready", version = 7, session = session, frame = tick,
            mode = mode, round = round_serial, p1 = f[1], p2 = f[2], x1 = f[1].x, x2 = f[2].x,
            hp1 = f[1].hp, hp2 = f[2].hp}
end

re.on_frame(function()
    tick = tick + 1
    local pressed = reframework:is_key_down(0x78)
    if pressed and not f9_down then toggle_capture() end
    f9_down = pressed
    local ok, data = pcall(snapshot)
    if not ok then data = {status = "api_error", detail = tostring(data)} end
    if data.status == "ready" or data.status ~= previous_status or tick % 30 == 0 then
        json.dump_file(filename, data)
        previous_status = data.status
    end
end)
