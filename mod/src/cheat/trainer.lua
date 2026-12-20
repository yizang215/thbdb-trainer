---=====================================
--- 东方栖霞园 修改器 Mod
--- THBDB Trainer
---
--- 注入方式：随 data 资源包一起打包，由 src/main.lua 在 FrameFunc/RenderFunc 中调用。
--- 所有作弊项都是「每帧强制」，不依赖内存扫描，不受 ASLR 影响。
---=====================================

local M = {}
_G.THBDB_CHEAT = M

local KEY = require("basic.keycode").LKEY
local GetKeyState = lstg.GetKeyState

M.VERSION = "2.1.0"

-- =====================================================================
-- 配置（安装时由 GUI 写入这里的默认值，运行时可用热键切换）
-- =====================================================================
M.cfg = {
	inf_life    = true,    -- 无限残机
	inf_bomb    = true,    -- 无限符卡
	invincible  = true,    -- 无敌
	max_power   = false,   -- 最大火力
	max_bonus   = false,   -- 满 Bonus
	max_hyper   = false,   -- 满 Hyper
	slow_bullet = false,   -- 子弹减速
	score_mult  = 1,       -- 分数倍率 1/2/5/10/100
	unlock_all  = false,   -- 全关卡解锁
	osd         = true,    -- 屏上显示状态
}

local SCORE_MULTS = { 1, 2, 5, 10, 100 }

-- =====================================================================
-- 配置自检：把任何类型错误就地纠正，绝不让错误的配置把游戏搞崩
-- =====================================================================
local function as_bool(v, default)
	if type(v) == 'boolean' then return v end
	if type(v) == 'number' then return v ~= 0 end
	if type(v) == 'string' then
		return v == 'true' or v == '1' or v == 'on'
	end
	return default
end

local function as_num(v, default)
	if type(v) == 'number' then return v end
	if type(v) == 'boolean' then return v and 1 or 0 end
	if type(v) == 'string' then
		local n = tonumber(v)
		if n then return n end
	end
	return default
end

for k, v in pairs({
	inf_life = true, inf_bomb = true, invincible = true,
	max_power = false, max_bonus = false, max_hyper = false,
	slow_bullet = false, unlock_all = false, osd = true,
}) do
	M.cfg[k] = as_bool(M.cfg[k], v)
end
M.cfg.score_mult = as_num(M.cfg.score_mult, 1)
if not SCORE_MULTS[M.cfg.score_mult] and M.cfg.score_mult ~= 1 then
	-- 允许任意数值倍率；只保证是个数字
end

-- =====================================================================
-- 热键（松开才能再次触发）
-- =====================================================================
local kstate = {}

local function trig(key)
	local down = GetKeyState(key)
	if down then
		if not kstate[key] then
			kstate[key] = true
			return true
		end
	else
		kstate[key] = false
	end
	return false
end

local function next_mult(cur)
	for i, v in ipairs(SCORE_MULTS) do
		if cur == v then
			return SCORE_MULTS[(i % #SCORE_MULTS) + 1]
		end
	end
	return 1
end

-- =====================================================================
-- 解锁全部关卡（写入 unlock 数据库）
-- =====================================================================
local UNLOCK_GROUPS = { "Easy", "Normal", "Hard", "Lunatic", "Ultra", "Extra" }

function M.do_unlock_all()
	local rec = system and system.record
	if not rec then return false end
	local ok = pcall(function()
		if rec.unlockPracticeMenu then rec.unlockPracticeMenu() end
		for _, g in ipairs(UNLOCK_GROUPS) do
			if rec.unlockGroup then
				pcall(rec.unlockGroup, g, "Reimu", false, true, true, true)
				pcall(rec.unlockGroup, g, "Marisa", false, true, true, true)
				pcall(rec.unlockGroup, g, "Sakuya", false, true, true, true)
			end
		end
		if rec.unlockExtra then pcall(rec.unlockExtra, "Reimu", true) end
	end)
	return ok
end

-- =====================================================================
-- 每帧执行
-- =====================================================================
local score_hooked = false

local function ensure_score_hook()
	if score_hooked then return end
	if not (system and system.addScore) then return end
	local orig = system.addScore
	system.addScore = function(n, ...)
		if M.cfg.score_mult > 1 and type(n) == "number" and n > 0 then
			n = n * M.cfg.score_mult
		end
		return orig(n, ...)
	end
	score_hooked = true
end

function M.update()
	-- ---------- 安装时选择「解锁全关卡」则开局自动执行一次 ----------
	if M.cfg.unlock_all and not M._unlocked then
		M._unlocked = true
		pcall(M.do_unlock_all)
	end

	-- ---------- 热键 ----------
	if trig(KEY.F1) then M.cfg.inf_life    = not M.cfg.inf_life    end
	if trig(KEY.F2) then M.cfg.inf_bomb    = not M.cfg.inf_bomb    end
	if trig(KEY.F3) then M.cfg.invincible  = not M.cfg.invincible  end
	if trig(KEY.F4) then M.cfg.max_power   = not M.cfg.max_power   end
	if trig(KEY.F5) then M.cfg.max_bonus   = not M.cfg.max_bonus   end
	if trig(KEY.F6) then M.cfg.slow_bullet = not M.cfg.slow_bullet end
	if trig(KEY.F7) then M.cfg.score_mult  = next_mult(M.cfg.score_mult) end
	if trig(KEY.F8) then M.cfg.osd         = not M.cfg.osd         end
	if trig(KEY.F9) then
		M.cfg.unlock_all = true
		M.do_unlock_all()
	end
	if trig(KEY.F10) then M.cfg.max_hyper  = not M.cfg.max_hyper   end

	-- ---------- 无敌 ----------
	-- player_class.hit() 里有 `if (not global.cheat) then` 保护，直接置位即可
	if M.cfg.invincible then
		global.cheat = true
		M._prev_invincible = true
	elseif M._prev_invincible then
		global.cheat = false
		M._prev_invincible = false
	end

	-- ---------- 无限残机 / 符卡 ----------
	if system and system.RES_MAX_LIFE then
		if M.cfg.inf_life and lstg.var.lifeleft
			and lstg.var.lifeleft < system.RES_MAX_LIFE then
			lstg.var.lifeleft = system.RES_MAX_LIFE
		end
		if M.cfg.inf_bomb and lstg.var.bomb
			and lstg.var.bomb < system.RES_MAX_BOMB then
			lstg.var.bomb = system.RES_MAX_BOMB
		end
	end

	-- ---------- 最大火力 ----------
	if M.cfg.max_power and system and system.PowerRank then
		pcall(function()
			local PR = system.PowerRank
			if PR.getMaxRank then PR.setRank(PR.getMaxRank()) end
			if PR.getMaxValue then PR.setValue(PR.getMaxValue()) end
		end)
	end

	-- ---------- 满 Bonus ----------
	if M.cfg.max_bonus and system and system.setBonus then
		pcall(system.setBonus, system.MAX_BONUS or 5000000)
	end

	-- ---------- 满 Hyper ----------
	if M.cfg.max_hyper and system and system.PowerRank then
		pcall(function()
			local PR = system.PowerRank
			if PR.getMaxHyperChipLeft and PR.setHyperChipLeft then
				PR.setHyperChipLeft(PR.getMaxHyperChipLeft())
			end
			if PR.getHyperMaxTime and PR.setHyperTime then
				PR.setHyperTime(PR.getHyperMaxTime())
			end
		end)
	end

	-- ---------- 子弹减速 ----------
	if M.cfg.slow_bullet then
		lstg.var.timeslow = 3
	elseif lstg.var.timeslow == 3 then
		lstg.var.timeslow = nil
	end

	-- ---------- 分数倍率 ----------
	ensure_score_hook()
end

-- =====================================================================
-- 屏上状态显示
-- =====================================================================
-- =====================================================================
-- 屏上状态显示
-- 挂进游戏自带的 LoopMgr 调试 HUD（和 "CHEAT MODE" 同一处绘制），
-- 位置/字体/缩放都由游戏自己处理，最稳。
-- =====================================================================
local hud_done = false

local function fmt_status()
	local p = {}
	if M.cfg.inf_life    then p[#p + 1] = "Life"  end
	if M.cfg.inf_bomb    then p[#p + 1] = "Bomb"  end
	if M.cfg.invincible  then p[#p + 1] = "NoDie" end
	if M.cfg.max_power   then p[#p + 1] = "Power" end
	if M.cfg.max_bonus   then p[#p + 1] = "Bonus" end
	if M.cfg.max_hyper   then p[#p + 1] = "Hyper" end
	if M.cfg.slow_bullet then p[#p + 1] = "Slow"  end
	if M.cfg.score_mult > 1 then p[#p + 1] = "x" .. M.cfg.score_mult end
	if #p == 0 then p[#p + 1] = "(all off)" end
	return "TRAINER " .. table.concat(p, " ")
end

local function safe(fn)
	return function(...)
		local ok, r = pcall(fn, ...)
		if ok then return r end
		return nil
	end
end

local function ensure_hud()
	if hud_done then return end
	local lm = ext and ext.loop_manager
	if not (lm and lm.addDebugInfo) then return end
	pcall(function()
		lm.loop_info = true          -- 打开调试信息 HUD
		lm:addDebugInfo("thbdb.trainer", safe(function()
			if not M.cfg.osd then return nil end
			return fmt_status()
		end))
		lm:addDebugInfo("thbdb.trainer.keys", safe(function()
			if not M.cfg.osd then return nil end
			return "F1 Life  F2 Bomb  F3 NoDie  F4 Power  F5 Bonus"
		end))
		lm:addDebugInfo("thbdb.trainer.keys2", safe(function()
			if not M.cfg.osd then return nil end
			return "F6 Slow  F7 Score x" .. tostring(M.cfg.score_mult) ..
				"  F8 OSD  F9 Unlock  F10 Hyper"
		end))
	end)
	hud_done = true
end

function M.render()
	ensure_hud()
end

return M
