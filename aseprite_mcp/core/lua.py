"""Reusable Lua snippets shared by tool modules.

These are embedded at the top of generated batch scripts. Scripts built
with them should print "ERROR:<message>" to signal failure and be run
through AsepriteCommand.execute_lua_script_checked.
"""

# Resolve a layer by name, searching inside groups.
#
#   1. An exact full-name match (including any "/") is tried first, breadth-
#      first, so a shallower layer wins over a deeper namesake and a layer or
#      group whose own name contains "/" is reachable directly.
#   2. Otherwise the name is read as a "group/child" path. Aseprite allows "/"
#      inside names, so segments are matched longest-prefix-first with
#      backtracking: "abc/x/y" resolves a group named "abc/x" then child "y",
#      yet a genuine "abc" -> "x" -> "y" hierarchy still resolves because a
#      dead-end longer prefix falls back to the shorter one. When two parses
#      are both valid the longest leading group name wins.
#
# Used for *operation* lookups — duplicate-name guards must stay top-level,
# since Aseprite permits the same name in different groups.
FIND_LAYER = """
local function find_layer(spr, name)
    local queue = {}
    for _, layer in ipairs(spr.layers) do queue[#queue + 1] = layer end
    local head = 1
    while head <= #queue do
        local layer = queue[head]
        head = head + 1
        if layer.name == name then return layer end
        if layer.isGroup then
            for _, child in ipairs(layer.layers) do queue[#queue + 1] = child end
        end
    end
    if not string.find(name, "/", 1, true) then return nil end
    local segs = {}
    for segment in string.gmatch(name, "[^/]+") do segs[#segs + 1] = segment end
    local function resolve(layers, i)
        for j = #segs, i, -1 do
            local cand = table.concat(segs, "/", i, j)
            for _, layer in ipairs(layers) do
                if layer.name == cand then
                    if j == #segs then return layer end
                    if layer.isGroup then
                        local found = resolve(layer.layers, j + 1)
                        if found then return found end
                    end
                end
            end
        end
        return nil
    end
    return resolve(spr.layers, 1)
end
"""

# What to say when find_layer() found nothing: the names there are, so the next
# call can use one of them.
LAYER_NOT_FOUND = """
local function layer_not_found(spr, name)
    local names = {}
    local function collect(layers, prefix)
        for _, layer in ipairs(layers) do
            names[#names + 1] = "'" .. prefix .. layer.name .. "'"
            if layer.isGroup then collect(layer.layers, prefix .. layer.name .. "/") end
        end
    end
    collect(spr.layers, "")
    local more = #names > 20 and (" and " .. (#names - 20) .. " more") or ""
    return "Layer not found: '" .. name .. "'. Layers: " .. table.concat(names, ", ", 1, math.min(#names, 20)) .. more
end
"""

# Hide every layer except `target` (and the groups holding it) so a later
# flatten() renders that layer alone. Run it on a clone, never the original.
# A hidden target is shown; children of a target group keep their own
# visibility. Returns true when the target was found under `layers`.
ISOLATE_LAYER = """
local function isolate_layer(layers, target)
    local found = false
    for _, layer in ipairs(layers) do
        if layer == target then
            layer.isVisible = true
            found = true
        elseif layer.isGroup and isolate_layer(layer.layers, target) then
            layer.isVisible = true
            found = true
        else
            layer.isVisible = false
        end
    end
    return found
end
"""

# Replace a cel's image with a canvas-sized image anchored at (0,0) so
# sprite-global coordinates can be used directly without cel offsets.
NORMALIZE_CEL = """
local function normalize_cel(spr, layer, frame, create)
    local cel = layer:cel(frame)
    if not cel then
        if not create then return nil end
        local img = Image(spr.width, spr.height, spr.colorMode)
        return spr:newCel(layer, frame, img, Point(0, 0))
    end
    if cel.position.x == 0 and cel.position.y == 0
       and cel.image.width == spr.width and cel.image.height == spr.height then
        return cel
    end
    local img = Image(spr.width, spr.height, spr.colorMode)
    img:drawImage(cel.image, cel.position)
    cel.image = img
    cel.position = Point(0, 0)
    return cel
end
"""

# Unlike normalization, grow a moved cel to include the canvas without
# discarding off-canvas pixels. Callers subtract the resulting cel position.
EXPAND_CEL = """
local function expand_cel(spr, layer, frame, create)
    if layer.isGroup or layer.isTilemap then error('Expected an image layer') end
    local cel = layer:cel(frame)
    if not cel then
        if not create then return nil end
        return spr:newCel(layer, frame, Image(spr.spec), Point(0, 0))
    end
    local x, y = cel.position.x, cel.position.y
    local left, top = math.min(x, 0), math.min(y, 0)
    local width = math.max(spr.width, x + cel.image.width) - left
    local height = math.max(spr.height, y + cel.image.height) - top
    if width ~= cel.image.width or height ~= cel.image.height then
        if width * height > 16777216 then error('Expanded cel exceeds 16 megapixels') end
        local spec = cel.image.spec
        spec.width, spec.height = width, height
        local image = Image(spec)
        image:drawImage(cel.image, Point(x - left, y - top))
        cel.image = image
        cel.position = Point(left, top)
    end
    return cel
end
"""

# Bounds-guarded putPixel.
PSET = """
local function pset(img, x, y, color)
    if x >= 0 and y >= 0 and x < img.width and y < img.height then
        img:putPixel(x, y, color)
    end
end
"""

# RGB <-> HSL conversion. h in [0,360), s and l in [0,1].
HSL = """
local function rgb_to_hsl(r, g, b)
    r, g, b = r / 255, g / 255, b / 255
    local maxc = math.max(r, g, b)
    local minc = math.min(r, g, b)
    local l = (maxc + minc) / 2
    if maxc == minc then return 0, 0, l end
    local d = maxc - minc
    local s
    if l > 0.5 then s = d / (2 - maxc - minc) else s = d / (maxc + minc) end
    local h
    if maxc == r then
        h = (g - b) / d
        if g < b then h = h + 6 end
    elseif maxc == g then
        h = (b - r) / d + 2
    else
        h = (r - g) / d + 4
    end
    return h * 60, s, l
end

local function hsl_to_rgb(h, s, l)
    h = h % 360
    if s <= 0 then
        local v = math.floor(l * 255 + 0.5)
        return v, v, v
    end
    local c = (1 - math.abs(2 * l - 1)) * s
    local hp = h / 60
    local x = c * (1 - math.abs(hp % 2 - 1))
    local r1, g1, b1 = 0, 0, 0
    if hp < 1 then r1, g1, b1 = c, x, 0
    elseif hp < 2 then r1, g1, b1 = x, c, 0
    elseif hp < 3 then r1, g1, b1 = 0, c, x
    elseif hp < 4 then r1, g1, b1 = 0, x, c
    elseif hp < 5 then r1, g1, b1 = x, 0, c
    else r1, g1, b1 = c, 0, x end
    local m = l - c / 2
    return math.floor((r1 + m) * 255 + 0.5),
           math.floor((g1 + m) * 255 + 0.5),
           math.floor((b1 + m) * 255 + 0.5)
end
"""
