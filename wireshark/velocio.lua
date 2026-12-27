-- Wireshark dissector for the Velocio PLC protocol over USB serial (CDC-ACM).
-- SPDX-License-Identifier: GPL-3.0-or-later
--
-- Copy to Wireshark's personal Lua plugin folder, or run: wireshark -X lua_script:velocio.lua
-- The protocol is described in docs/protocol.md. It was read from vBuilder's code and
-- has not been checked against traffic from a real PLC.

local velocio = Proto("velocio", "Velocio PLC Protocol")

local MAGIC, HEADER, ACK, NAK = 0x56, 6, 0x06, 0x15
local USB_PRODUCT = 0x1cbe0002 -- Vendor ID, product ID.

local OPCODES = {
  [0x01] = "Write Rung", [0x03] = "Object Data Association Write",
  [0x04] = "Object Data Association Read", [0x06] = "Start Subroutine",
  [0x08] = "Define Subroutine Tags", [0x09] = "Write Tagname", [0x0a] = "Read Tagname",
  [0x0b] = "Read Subroutine Tag Definition", [0x0c] = "Write Subroutine Data Pointers",
  [0x0d] = "Read Subroutine Data Pointers", [0x0e] = "Write Subroutine Data Association",
  [0x0f] = "Read Subroutine Data Association", [0x10] = "Read Data", [0x11] = "Write Data",
  [0x12] = "Define IO Association", [0x13] = "Read Module Definition (13)",
  [0x14] = "Read Module Definition", [0x20] = "Write Module Configuration",
  [0x21] = "Read Module Configuration", [0x30] = "Write Object Data Interface",
  [0x31] = "Read Object Data Interface", [0x40] = "Read Error Log",
  [0x50] = "Write Debounce Times", [0x90] = "Define Modbus Association",
  [0x91] = "Set Clock", [0x92] = "Read Clock", [0x93] = "Define Data Log",
  [0x94] = "Read Data Log Setup", [0x95] = "Read Data Log Record",
  [0x98] = "Define CAN Association", [0xa0] = "Request Remote Data Link",
  [0xa1] = "Request Data Push", [0xa2] = "Push Data",
  [0xa7] = "Define Remote Device IP Address", [0xa8] = "Define Remote Data Association",
  [0xaa] = "Erase Program Memory", [0xab] = "General Program Data Write",
  [0xac] = "General Program Data Read", [0xad] = "Write Port Configuration",
  [0xbb] = "General Program Data Write (Raptor expansion)", [0xc9] = "Calibration",
  [0xca] = "Run Calibration", [0xe0] = "Read Module General Definition",
  [0xe1] = "Read Port Definition", [0xe2] = "Write Module Name",
  [0xe3] = "Write Module Definition", [0xf0] = "Set PAC Mode", [0xf1] = "PAC Control",
  [0xf3] = "Read Status", [0xf4] = "Breakpoints", [0xf5] = "Read Call Stack",
  [0xf6] = "Write Program Checksum", [0xf7] = "Read Program Checksum",
  [0xf8] = "Read Number of Global Tagnames", [0xf9] = "Activate Boot Loader",
  [0xfa] = "Erase Master Code Memory", [0xfb] = "Write Master Program Data",
  [0xfc] = "Start Application Program", [0xfd] = "Program Checksum Verify",
  [0xfe] = "Set/Read IP Address", [0xff] = "First Firmware Record",
}
local CONTROLS = { "Start", "Stop", "Step into", "Step out", "Step over", "Restart" }
local MODES = { "Run", "Debug" }
local RUN_STATES = { "Running", "Stopped" }
local STATUSES = { [ACK] = "Accepted (ACK)", [NAK] = "Refused (NAK)" }
local ERRORS = {
  "Overflow", "Underflow", "Divide by zero", "Range", "Index",
  "Pass-by-reference index", "Resource overflow", "Excessive logic time",
}
local BOARDS = { [0x1000] = "Ace 11/22/222", [0x1110] = "Branch 11/22/221" }
local PORT_CONFIGS = { [1] = "Serial", [2] = "Thermocouple", [3] = "Analog out", [6] = "CAN" }
local ROUTES = {
  [0xffff] = "Main CPU", [0x0fff] = "Module 1", [0x1fff] = "Module 2",
  [0x00ff] = "Module 3", [0x01ff] = "Module 4", [0x10ff] = "Module 5",
  [0x11ff] = "Module 6", [0x000f] = "Module 7", [0x001f] = "Module 8",
  [0x010f] = "Module 9", [0x011f] = "Module 10", [0x100f] = "Module 11",
  [0x101f] = "Module 12", [0x110f] = "Module 13", [0x111f] = "Module 14",
  [0x0000] = "Raptor module 1", [0x0001] = "Raptor module 2", [0x0002] = "Raptor module 3",
  [0x0003] = "Raptor module 4", [0x0004] = "Raptor module 5",
  [0xff00] = "Bootloader",
}

local f = {}
local function field(name, kind, label, ...)
  f[name] = ProtoField[kind]("velocio." .. name, label, ...)
end
field("magic", "uint8", "Magic", base.HEX)
field("routing", "uint16", "Routing", base.HEX, ROUTES)
field("zero", "uint8", "Zero", base.HEX)
field("length", "uint8", "Length", base.DEC)
field("boot_byte", "uint8", "Bootloader byte, meaning not known", base.HEX)
field("opcode", "uint8", "Opcode", base.HEX, OPCODES)
field("status", "uint8", "Status", base.HEX, STATUSES)
field("is_reply", "bool", "Reply")
field("payload", "bytes", "Data")
field("fragment", "bytes", "Frame fragment")
field("reassembled_in", "framenum", "Reassembled in")
field("response_in", "framenum", "Reply in", base.NONE, frametype.RESPONSE)
field("request_in", "framenum", "Request in", base.NONE, frametype.REQUEST)
field("response_time", "relative_time", "Time since request")
field("control", "uint8", "Action", base.DEC, CONTROLS)
field("mode", "uint8", "Mode", base.DEC, MODES)
field("run_state", "uint8", "State", base.DEC, RUN_STATES, 0x0f)
field("fault", "bool", "Fault", 8, nil, 0x20)
field("rung", "uint16", "Rung", base.DEC)
field("object", "uint16", "Object", base.DEC)
field("count", "uint8", "Count", base.DEC)
field("warnings", "uint8", "Warnings", base.DEC)
field("error_code", "uint8", "Error", base.DEC, ERRORS)
field("index", "uint16", "Index", base.DEC)
field("name", "string", "Name")
field("tag_index", "uint16", "Tag data index", base.DEC)
field("tag_mask", "uint16", "Tag bit mask", base.HEX)
field("target", "uint16", "Module asked about", base.HEX, ROUTES)
field("description", "uint16", "Description format", base.HEX,
  { [0xeeaa] = "Current", [0xffff] = "No module present" })
field("board_type", "uint16", "Board type", base.HEX, BOARDS)
field("firmware", "uint16", "Firmware version", base.HEX)
field("codes", "bytes", "Organization and product codes")
field("detail", "uint16", "Detail word", base.HEX)
field("list", "uint8", "List index", base.DEC)
field("start", "uint16", "Start position", base.DEC)
field("sub_data", "uint16", "Subroutine data base + object", base.DEC)
field("words", "uint8", "Element words", base.DEC)
field("elements", "bytes", "Elements")
field("values", "bytes", "Values")
field("checksum", "uint32", "Program checksum", base.DEC)
field("module", "uint8", "Module number", base.DEC)
field("port_config", "uint8", "Port type", base.DEC, PORT_CONFIGS)
field("seconds", "uint32", "Seconds", base.DEC)
field("ip", "ipv4", "IP address")
velocio.fields = f

local e = {
  refused = ProtoExpert.new("velocio.refused", "Request was not accepted",
    expert.group.RESPONSE_CODE, expert.severity.WARN),
  fault = ProtoExpert.new("velocio.fault.expert", "PLC reports a fault",
    expert.group.RESPONSE_CODE, expert.severity.WARN),
  length = ProtoExpert.new("velocio.length.invalid", "Length does not match the data",
    expert.group.MALFORMED, expert.severity.WARN),
  incomplete = ProtoExpert.new("velocio.incomplete", "The rest of this frame was not captured",
    expert.group.REASSEMBLE, expert.severity.WARN),
  retry = ProtoExpert.new("velocio.retry", "Repeat of a request that had no reply",
    expert.group.SEQUENCE, expert.severity.NOTE),
}
velocio.experts = { e.refused, e.fault, e.length, e.incomplete, e.retry }

-- State built on the first pass through the capture, then only read.
local packets -- Packet number to { frames = {...}, fragment = {...} }.
local pending -- Direction to the frame still being collected.
local last_request -- Device to its latest request.

function velocio.init()
  packets, pending, last_request = {}, {}, {}
end

local function u16(data, offset) -- Offset counts from 0, as in the documentation.
  return data:byte(offset + 1) * 256 + data:byte(offset + 2)
end

-- Link a request and its reply. Requests never overlap, so the latest one is enough.
local function match(frame, number, time, device, is_reply)
  local opcode, request = frame.data:byte(6), last_request[device]
  if not is_reply then
    frame.retry = request ~= nil and not request.response_in and request.data == frame.data
    frame.time = time
    last_request[device] = frame
  elseif request and request.data:byte(6) == opcode and not request.response_in then
    request.response_in = number
    frame.request, frame.response_time = request, time - request.time
  end
  frame.number = number
end

-- The bootloader puts the length in byte 3, which is zero in all other frames.
local function stated_size(data, position)
  local bootloader = data:byte(position + 4)
  return bootloader ~= 0 and bootloader or data:byte(position + 5)
end

-- Split one USB transfer into frames, joining it to an unfinished frame if there is one.
-- Return nil if it is not Velocio data.
local function collect(data, number, time, key, device, is_reply)
  local packet, open = { frames = {} }, pending[key]
  if open and data:byte(1) == MAGIC and #data >= HEADER and stated_size(data, 0) == #data then
    open, pending[key] = nil, nil -- A whole new frame: the old one was never finished.
  end
  if not open and data:byte(1) ~= MAGIC then return nil end
  if not is_reply then pending["reply " .. device] = nil end

  local joined = open and #open.data or 0
  if open then data = open.data .. data end
  local position = 0
  while position < #data and data:byte(position + 1) == MAGIC do
    local left = #data - position
    local size = left >= 5 and stated_size(data, position) or 0xff
    if left >= HEADER and size < HEADER then size = left end -- vBuilder ignores the length.
    if size > left then
      local parts = position == 0 and open and open.parts or {}
      packet.fragment = { offset = math.max(position - joined, 0), data = data:sub(position + 1) }
      parts[#parts + 1] = packet.fragment
      pending[key] = { data = data:sub(position + 1), parts = parts }
      return packet
    end
    local frame = { data = data:sub(position + 1, position + size), offset = position - joined }
    if position == 0 and open then
      for _, part in ipairs(open.parts) do part.reassembled_in = number end
    end
    match(frame, number, time, device, is_reply)
    packet.frames[#packet.frames + 1] = frame
    position = position + size
  end
  pending[key] = nil
  return packet
end

local function text(range) -- Names are padded with spaces, zeros, or FF.
  return (range:raw():gsub("[\0\255].*", ""):gsub("%s+$", ""))
end

local function add_name(tree, range)
  local name = text(range)
  tree:add(f.name, range, name)
  return '"' .. name .. '"'
end

local function add_positions(tree, tvb, offset, count) -- Pairs of rung and object.
  for i = 0, count - 1 do
    if tvb:len() < offset + 4 then return end
    local entry = tree:add(velocio, tvb(offset, 4), "Position " .. i + 1)
    entry:add(f.rung, tvb(offset, 2))
    entry:add(f.object, tvb(offset + 2, 2))
    offset = offset + 4
  end
end

-- 32-bit values sent to the PLC have their low word first.
local function add_checksum(tree, tvb, offset)
  local range = tvb(offset, 4)
  local sum = tvb(offset + 2, 2):uint() * 256 + tvb(offset, 1):uint()
  tree:add(f.checksum, range, sum)
  tree:add(f.module, tvb(offset + 1, 1))
  return tostring(sum)
end

local function add_firmware(tree, range)
  local value = range:uint()
  local version = string.format("%d.%02d", math.floor(value / 16), value % 16)
  if value == 0xffff then version = "not given" end
  tree:add(f.firmware, range):append_text(" (" .. version .. ")")
  return version
end

-- Each decoder gets (tree, tvb), where tvb is the whole frame, and may return a summary.
-- MINIMUM_* is the frame length it needs; shorter frames are shown as plain data.
local requests, replies = {}, {}
local function on(where, opcode, minimum, decode)
  where[opcode] = { minimum = minimum, decode = decode }
end

on(requests, 0xf1, 7, function(tree, tvb)
  tree:add(f.control, tvb(6, 1))
  return CONTROLS[tvb(6, 1):uint()]
end)
on(requests, 0xf0, 7, function(tree, tvb)
  tree:add(f.mode, tvb(6, 1))
  return MODES[tvb(6, 1):uint()]
end)
on(replies, 0xf3, 9, function(tree, tvb)
  tree:add(f.mode, tvb(7, 1))
  tree:add(f.run_state, tvb(8, 1))
  tree:add(f.fault, tvb(8, 1))
  local state, fault = tvb(8, 1):bitfield(4, 4), tvb(8, 1):bitfield(2, 1) == 1
  local summary = RUN_STATES[state] or "Unknown state"
  if state == 2 and tvb:len() >= 15 then
    tree:add(f.rung, tvb(9, 2))
    tree:add(f.object, tvb(13, 2))
    summary = summary .. " at rung " .. tvb(9, 2):uint()
  end
  if fault then
    tree:add_proto_expert_info(e.fault)
    summary = summary .. ", FAULT"
  end
  return summary
end)
on(replies, 0xf5, 8, function(tree, tvb)
  tree:add(f.count, tvb(7, 1)):prepend_text("Call depth: ")
  add_positions(tree, tvb, 8, tvb(7, 1):uint() + 1)
end)
on(requests, 0xf4, 7, function(tree, tvb)
  local kind = ({ [0] = "Read", [1] = "Set/clear" })[tvb(6, 1):uint()]
  tree:add(f.payload, tvb(6)):append_text(" (" .. (kind or "Unknown") .. ")")
  if kind == "Set/clear" then
    for offset = 7, tvb:len() - 4, 4 do
      local rung = tvb(offset, 2):uint()
      if rung ~= 0xffff then
        tree:add(f.rung, tvb(offset, 2), rung - 1):append_text(" (breakpoint)")
      end
    end
  end
  return kind
end)
on(replies, 0x40, 9, function(tree, tvb)
  local errors, warnings = tvb(7, 1):uint(), tvb(8, 1):uint()
  tree:add(f.count, tvb(7, 1)):append_text(" (errors)")
  tree:add(f.warnings, tvb(8, 1))
  for i = 0, errors + warnings - 1 do
    local offset = 9 + 5 * i
    if tvb:len() < offset + 5 then break end
    local entry = tree:add(velocio, tvb(offset, 5), "Entry " .. i + 1)
    entry:add(f.rung, tvb(offset, 2))
    entry:add(f.object, tvb(offset + 2, 2))
    entry:add(f.error_code, tvb(offset + 4, 1))
  end
  return errors .. " errors, " .. warnings .. " warnings"
end)

on(requests, 0x14, 8, function(tree, tvb)
  tree:add(f.target, tvb(6, 2))
  return ROUTES[tvb(6, 2):uint()]
end)
on(replies, 0x14, 11, function(tree, tvb)
  tree:add(f.target, tvb(7, 2))
  tree:add(f.description, tvb(9, 2))
  local kind = tvb(9, 2):uint()
  if kind == 0xffff then return "No module" end
  if kind ~= 0xeeaa or tvb:len() < 27 then
    if tvb:len() > 11 then tree:add(f.payload, tvb(11)) end
    return
  end
  tree:add(f.board_type, tvb(11, 2))
  local version = add_firmware(tree, tvb(13, 2))
  tree:add(f.codes, tvb(15, 4))
  for offset = 19, 25, 2 do tree:add(f.detail, tvb(offset, 2)) end
  return (BOARDS[tvb(11, 2):uint()] or "Unknown board") .. ", firmware " .. version
end)

on(requests, 0x10, 13, function(tree, tvb)
  tree:add(f.list, tvb(6, 1))
  tree:add(f.start, tvb(7, 2))
  tree:add(f.count, tvb(9, 1))
  tree:add(f.sub_data, tvb(10, 2))
  tree:add(f.words, tvb(12, 1))
  if tvb:len() > 13 then tree:add(f.elements, tvb(13)) end
  return tvb(9, 1):uint() .. " values"
end)
on(replies, 0x10, 11, function(tree, tvb)
  tree:add(f.list, tvb(7, 1))
  tree:add(f.start, tvb(8, 2))
  tree:add(f.count, tvb(10, 1))
  if tvb:len() > 11 then tree:add(f.values, tvb(11)) end
  return tvb(10, 1):uint() .. " values"
end)

on(requests, 0x01, 8, function(tree, tvb)
  tree:add(f.rung, tvb(6, 2))
  if tvb:len() > 8 then tree:add(f.payload, tvb(8)) end
  return "rung " .. tvb(6, 2):uint()
end)
on(requests, 0x09, 24, function(tree, tvb)
  tree:add(f.index, tvb(6, 2))
  local name = add_name(tree, tvb(8, 16))
  if tvb:len() >= 30 then
    tree:add(f.tag_index, tvb(26, 2))
    tree:add(f.tag_mask, tvb(28, 2))
  end
  if tvb:len() > 24 then tree:add(f.payload, tvb(24)) end
  return name
end)
on(requests, 0x08, 28, function(tree, tvb)
  tree:add(f.index, tvb(6, 2))
  local name = add_name(tree, tvb(8, 20))
  if tvb:len() > 28 then tree:add(f.payload, tvb(28)) end
  return name
end)
on(requests, 0x12, 40, function(tree, tvb)
  tree:add(f.target, tvb(6, 2))
  tree:add(f.board_type, tvb(8, 2))
  add_firmware(tree, tvb(10, 2))
  tree:add(f.codes, tvb(12, 4))
  local name = add_name(tree, tvb(16, 24))
  if tvb:len() > 40 then tree:add(f.payload, tvb(40)) end
  return name
end)
for opcode, size in pairs({ [0x0a] = 16, [0x0b] = 20 }) do
  on(requests, opcode, 8, function(tree, tvb)
    tree:add(f.index, tvb(6, 2))
    return "index " .. tvb(6, 2):uint()
  end)
  on(replies, opcode, 9 + size, function(tree, tvb)
    tree:add(f.index, tvb(7, 2))
    if tvb(9, 2):uint() == 0xffff then return "index " .. tvb(7, 2):uint() .. ", unused" end
    local name = add_name(tree, tvb(9, size))
    if tvb:len() > 9 + size then tree:add(f.payload, tvb(9 + size)) end
    return name
  end)
end
on(requests, 0xad, 7, function(tree, tvb)
  tree:add(f.port_config, tvb(6, 1))
  if tvb:len() > 7 then tree:add(f.payload, tvb(7)) end
  return PORT_CONFIGS[tvb(6, 1):uint()]
end)
on(requests, 0xf6, 10, function(tree, tvb) return add_checksum(tree, tvb, 6) end)
on(replies, 0xf7, 11, function(tree, tvb) return add_checksum(tree, tvb, 7) end)
local function add_clock(tree, range) -- Seconds since 2014 in local time.
  local when = os.date("!%Y-%m-%d %H:%M:%S", range:uint() + 1388534400)
  tree:add(f.seconds, range):append_text(" (" .. when .. ")")
  return when
end
on(requests, 0x91, 10, function(tree, tvb) return add_clock(tree, tvb(6, 4)) end)
on(replies, 0x92, 11, function(tree, tvb) return add_clock(tree, tvb(7, 4)) end)
on(requests, 0xfe, 12, function(tree, tvb)
  if tvb(6, 1):uint() ~= 1 then return "Read" end
  tree:add(f.ip, tvb(7, 4))
  return "Set " .. tostring(tvb(7, 4):ipv4())
end)
on(replies, 0xfe, 11, function(tree, tvb)
  if tvb(6, 1):uint() == 2 then
    tree:add(f.ip, tvb(7, 4))
    return tostring(tvb(7, 4):ipv4())
  end
end)

local function decode(where, tree, tvb, from)
  local decoder = where[tvb(5, 1):uint()]
  if decoder and tvb:len() >= decoder.minimum then return decoder.decode(tree, tvb) end
  if tvb:len() > from then tree:add(f.payload, tvb(from)) end
end

local function show_frame(frame, tvb, root, is_reply)
  local tree = root:add(velocio, tvb())
  local opcode, bootloader = tvb(5, 1):uint(), tvb(3, 1):uint() ~= 0
  local size = tvb(bootloader and 3 or 4, 1):uint()
  tree:add(f.magic, tvb(0, 1))
  tree:add(f.routing, tvb(1, 2))
  if not bootloader then tree:add(f.zero, tvb(3, 1)) end
  local length = tree:add(f.length, tvb(bootloader and 3 or 4, 1))
  if bootloader then tree:add(f.boot_byte, tvb(4, 1)) end
  if size ~= tvb:len() then length:add_proto_expert_info(e.length) end
  tree:add(f.opcode, tvb(5, 1))
  tree:add(f.is_reply, is_reply):set_generated()

  local summary = OPCODES[opcode] or string.format("Opcode 0x%02x", opcode)
  local detail
  if is_reply then
    if tvb:len() > 6 then
      local status = tvb(6, 1):uint()
      local answered = status == ACK or (opcode == 0xfe and status == 2)
      local item = tree:add(f.status, tvb(6, 1))
      if not answered then item:add_proto_expert_info(e.refused) end
      -- Name the action that is being answered, such as Stop.
      local request = frame.request
      if request and #request.data > 6 then
        local names = ({ [0xf1] = CONTROLS, [0xf0] = MODES })[opcode]
        detail = names and names[request.data:byte(7)]
      end
      if answered then
        detail = decode(replies, tree, tvb, 7) or detail
      elseif tvb:len() > 7 then
        tree:add(f.payload, tvb(7))
      end
      local outcome = answered and "OK" or status == NAK and "REFUSED"
        or string.format("status 0x%02x", status)
      detail = detail and detail .. ", " .. outcome or outcome
    end
    if frame.request then
      tree:add(f.request_in, frame.request.number):set_generated()
      tree:add(f.response_time, NSTime.new(math.floor(frame.response_time),
        math.floor(frame.response_time % 1 * 1e9))):set_generated()
    end
  else
    detail = decode(requests, tree, tvb, 6)
    if frame.response_in then tree:add(f.response_in, frame.response_in):set_generated() end
    if frame.retry then tree:add_proto_expert_info(e.retry) end
  end
  if detail then summary = summary .. ": " .. detail end
  local route = tvb(1, 2):uint()
  if route ~= 0xffff then
    summary = summary .. " [" .. (ROUTES[route] or string.format("0x%04x", route)) .. "]"
  end
  tree:append_text(", " .. (is_reply and "Reply" or "Request") .. ", " .. summary)
  return (is_reply and "Reply    " or "Request  ") .. summary
end

function velocio.dissector(tvb, pinfo, root)
  if tvb:len() == 0 then return 0 end
  local source, destination = tostring(pinfo.src), tostring(pinfo.dst)
  local is_reply = destination == "host"
  -- Addresses look like 1.5.2: bus, device, endpoint. Endpoints differ by direction.
  local device = (is_reply and source or destination):gsub("%.%d+$", "")
  local key = (is_reply and "reply " or "request ") .. device

  local packet = packets[pinfo.number]
  if not packet then
    if pinfo.visited then return 0 end
    packet = collect(tvb:raw(), pinfo.number, pinfo.rel_ts, key, device, is_reply)
    if not packet then return 0 end
    packets[pinfo.number] = packet
  end

  pinfo.cols.protocol = "Velocio"
  local lines = {}
  for _, frame in ipairs(packet.frames) do
    local range
    if frame.offset >= 0 then
      range = tvb(frame.offset, #frame.data):tvb()
    else
      range = ByteArray.new(frame.data, true):tvb("Reassembled Velocio frame")
    end
    lines[#lines + 1] = show_frame(frame, range, root, is_reply)
  end
  local fragment = packet.fragment
  if fragment then
    local tree = root:add(velocio, tvb(fragment.offset), "Velocio PLC Protocol, fragment")
    tree:add(f.fragment, tvb(fragment.offset))
    if fragment.reassembled_in then
      tree:add(f.reassembled_in, fragment.reassembled_in):set_generated()
    elseif pinfo.visited then
      tree:add_proto_expert_info(e.incomplete)
    end
    lines[#lines + 1] = "[Fragment]"
  end
  pinfo.cols.info = table.concat(lines, " | ")
  return tvb:len()
end

-- Recognize the traffic when the capture missed the device's USB descriptors, which are
-- sent only when it is plugged in. Without them Wireshark cannot know the product ID.
local function heuristic(tvb, pinfo, root)
  if tvb:len() == 0 then return false end
  local seen = packets[pinfo.number] ~= nil
  if not seen then
    local source, destination = tostring(pinfo.src), tostring(pinfo.dst)
    local is_reply = destination == "host"
    local device = (is_reply and source or destination):gsub("%.%d+$", "")
    if not pending[(is_reply and "reply " or "request ") .. device] then
      if tvb:len() < HEADER or tvb(0, 1):uint() ~= MAGIC
        or not OPCODES[tvb(5, 1):uint()] then return false end
      local route, size = tvb(1, 2):uint(), tvb(4, 1):uint()
      if tvb(3, 1):uint() ~= 0 then
        if route ~= 0xff00 or tvb(5, 1):uint() < 0xf9 then return false end
        size = tvb(3, 1):uint()
      end
      if not ROUTES[route] or size > 0 and size < HEADER then return false end
    end
  end
  return velocio.dissector(tvb, pinfo, root) > 0
end

velocio:register_heuristic("usb.bulk", heuristic)
DissectorTable.get("usb.product"):add(USB_PRODUCT, velocio)
