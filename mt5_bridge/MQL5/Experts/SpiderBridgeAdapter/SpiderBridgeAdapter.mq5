//+------------------------------------------------------------------+
//| SpiderBridgeAdapter.mq5                                          |
//| Minimal MT5-side Bridge Adapter for the Windows Python runner.   |
//|                                                                  |
//| TRACK STATUS: LOCKED_FALLBACK                                    |
//| Primary runtime path remains the Python worker. This EA is a     |
//| fallback/strategic adapter only and is not production-active.    |
//| Do not deploy broadly, attach to live/user slots, or promote     |
//| without explicit user approval and all Bridge promotion gates.    |
//|                                                                  |
//| P0 scope only:                                                   |
//| - HEARTBEAT                                                      |
//| - GET_ACCOUNT                                                    |
//| - PLACE_ORDER_DRY_RUN                                            |
//|                                                                  |
//| This EA is not a strategy bot. It never decides entries/exits and |
//| does not call MT5 trade APIs in P0. Python remains the strategy/ |
//| risk owner.                                                      |
//|                                                                  |
//| Promotion gates before any production use: HEARTBEAT=PASS,       |
//| GET_ACCOUNT=PASS, PLACE_ORDER_DRY_RUN=PASS, NO_REAL_ORDER=YES,   |
//| SECRET_SCAN=PASS, START_STOP_SANDBOX=PASS, user approval=YES.    |
//+------------------------------------------------------------------+
#property strict
#property version   "0.100"
#property description "Minimal file-queue bridge adapter. No strategy logic. No real orders in P0."

input string InpSlotId = "slot_01";
input string InpBridgeRoot = "bridge";
input string InpAllowedSymbols = "XAUUSD";
input double InpMaxLot = 0.01;
input int InpTimerSec = 1;

string g_seen_idempotency_keys[];

string JoinPath(const string a, const string b)
{
   if(StringLen(a) == 0)
      return b;
   if(StringSubstr(a, StringLen(a) - 1, 1) == "\\")
      return a + b;
   return a + "\\" + b;
}

string InboxDir() { return JoinPath(InpBridgeRoot, "inbox"); }
string OutboxDir() { return JoinPath(InpBridgeRoot, "outbox"); }
string HeartbeatDir() { return JoinPath(InpBridgeRoot, "heartbeat"); }
string ProcessedDir() { return JoinPath(InpBridgeRoot, "processed"); }
string FailedDir() { return JoinPath(InpBridgeRoot, "failed"); }

string JsonEscape(string value)
{
   StringReplace(value, "\\", "\\\\");
   StringReplace(value, "\"", "\\\"");
   StringReplace(value, "\r", "\\r");
   StringReplace(value, "\n", "\\n");
   return value;
}

string JsonString(const string value)
{
   return "\"" + JsonEscape(value) + "\"";
}

bool WriteTextFile(const string relative_path, const string content)
{
   int handle = FileOpen(relative_path + ".tmp", FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return false;
   FileWriteString(handle, content);
   FileClose(handle);
   FileDelete(relative_path);
   return FileMove(relative_path + ".tmp", 0, relative_path, 0);
}

void EnsureFolder(const string relative_path)
{
   FolderCreate(relative_path, 0);
}

void EnsureBridgeFolders()
{
   EnsureFolder(InpBridgeRoot);
   EnsureFolder(InboxDir());
   EnsureFolder(OutboxDir());
   EnsureFolder(HeartbeatDir());
   EnsureFolder(ProcessedDir());
   EnsureFolder(FailedDir());
}

string ReadTextFile(const string relative_path)
{
   int handle = FileOpen(relative_path, FILE_READ | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return "";
   string out = "";
   while(!FileIsEnding(handle))
      out += FileReadString(handle);
   FileClose(handle);
   return out;
}

string ExtractString(const string json, const string key, const string fallback = "")
{
   string pattern = "\"" + key + "\"";
   int pos = StringFind(json, pattern);
   if(pos < 0)
      return fallback;
   pos = StringFind(json, ":", pos);
   if(pos < 0)
      return fallback;
   pos++;
   while(pos < StringLen(json) && (StringGetCharacter(json, pos) == ' ' || StringGetCharacter(json, pos) == '\t'))
      pos++;
   if(pos >= StringLen(json))
      return fallback;
   if(StringGetCharacter(json, pos) != '"')
   {
      int end_raw = pos;
      while(end_raw < StringLen(json) && StringGetCharacter(json, end_raw) != ',' && StringGetCharacter(json, end_raw) != '}')
         end_raw++;
      return StringSubstr(json, pos, end_raw - pos);
   }
   pos++;
   int end = pos;
   while(end < StringLen(json))
   {
      if(StringGetCharacter(json, end) == '"' && StringGetCharacter(json, end - 1) != '\\')
         break;
      end++;
   }
   return StringSubstr(json, pos, end - pos);
}

long ExtractLong(const string json, const string key, const long fallback = 0)
{
   string value = ExtractString(json, key, "");
   if(StringLen(value) == 0)
      return fallback;
   return (long)StringToInteger(value);
}

double ExtractDoubleFromPayload(const string json, const string key, const double fallback = 0.0)
{
   string value = ExtractString(json, key, "");
   if(StringLen(value) == 0)
      return fallback;
   return StringToDouble(value);
}

bool ExtractBool(const string json, const string key, const bool fallback = false)
{
   string value = ExtractString(json, key, "");
   StringToLower(value);
   if(value == "true" || value == "1")
      return true;
   if(value == "false" || value == "0")
      return false;
   return fallback;
}

bool SymbolAllowed(const string symbol)
{
   if(StringLen(InpAllowedSymbols) == 0)
      return true;
   string normalized = "," + InpAllowedSymbols + ",";
   string candidate = "," + symbol + ",";
   StringReplace(normalized, " ", "");
   StringReplace(candidate, " ", "");
   return StringFind(normalized, candidate) >= 0;
}

bool SeenIdempotencyKey(const string key)
{
   if(StringLen(key) == 0)
      return false;
   for(int i = 0; i < ArraySize(g_seen_idempotency_keys); i++)
   {
      if(g_seen_idempotency_keys[i] == key)
         return true;
   }
   return false;
}

void RememberIdempotencyKey(const string key)
{
   if(StringLen(key) == 0 || SeenIdempotencyKey(key))
      return;
   int size = ArraySize(g_seen_idempotency_keys);
   ArrayResize(g_seen_idempotency_keys, size + 1);
   g_seen_idempotency_keys[size] = key;
   if(ArraySize(g_seen_idempotency_keys) > 512)
   {
      for(int i = 1; i < ArraySize(g_seen_idempotency_keys); i++)
         g_seen_idempotency_keys[i - 1] = g_seen_idempotency_keys[i];
      ArrayResize(g_seen_idempotency_keys, 512);
   }
}

string BaseResponse(
   const string command_id,
   const string command_type,
   const string deployment_id,
   const bool accepted,
   const string status,
   const string reason
)
{
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   bool connected = (bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   string json = "{";
   json += "\"schema_version\":1,";
   json += "\"command_id\":" + JsonString(command_id) + ",";
   json += "\"deployment_id\":" + JsonString(deployment_id) + ",";
   json += "\"slot_id\":" + JsonString(InpSlotId) + ",";
   json += "\"command_type\":" + JsonString(command_type) + ",";
   json += "\"accepted\":" + (accepted ? "true" : "false") + ",";
   json += "\"status\":" + JsonString(status) + ",";
   json += "\"reason\":" + JsonString(reason) + ",";
   json += "\"processed_at_ms\":" + (string)GetTickCount64() + ",";
   json += "\"account_login\":" + (string)login + ",";
   json += "\"server\":" + JsonString(server) + ",";
   json += "\"terminal_connected\":" + (connected ? "true" : "false") + ",";
   json += "\"bridge_ready\":true";
   return json;
}

bool AccountGatePass(const long expected_login, string &reason)
{
   long actual_login = AccountInfoInteger(ACCOUNT_LOGIN);
   bool connected = (bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   if(!connected)
   {
      reason = "terminal_not_connected";
      return false;
   }
   if(expected_login <= 0)
   {
      reason = "account_login_expected_required";
      return false;
   }
   if(actual_login != expected_login)
   {
      reason = "account_login_mismatch";
      return false;
   }
   reason = "";
   return true;
}

string HandleGetAccount(const string command_id, const string command_type, const string deployment_id, const long expected_login)
{
   string reason = "";
   bool ok = AccountGatePass(expected_login, reason);
   string response = BaseResponse(command_id, command_type, deployment_id, ok, ok ? "OK" : "REJECTED", reason);
   response += ",\"payload\":{";
   response += "\"balance\":" + DoubleToString(AccountInfoDouble(ACCOUNT_BALANCE), 2) + ",";
   response += "\"equity\":" + DoubleToString(AccountInfoDouble(ACCOUNT_EQUITY), 2) + ",";
   response += "\"margin\":" + DoubleToString(AccountInfoDouble(ACCOUNT_MARGIN), 2) + ",";
   response += "\"trade_allowed\":" + ((bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ? "true" : "false");
   response += "}}";
   return response;
}

string HandleDryRun(const string request, const string command_id, const string command_type, const string deployment_id, const long expected_login)
{
   string reason = "";
   bool ok = AccountGatePass(expected_login, reason);
   bool dry_run = ExtractBool(request, "dry_run", true);
   string symbol = ExtractString(request, "symbol", ExtractString(request, "symbol", ""));
   double volume = ExtractDoubleFromPayload(request, "volume", 0.0);
   if(ok && !dry_run)
   {
      ok = false;
      reason = "dry_run_required";
   }
   if(ok && !SymbolAllowed(symbol))
   {
      ok = false;
      reason = "symbol_not_allowed";
   }
   if(ok && volume <= 0.0)
   {
      ok = false;
      reason = "positive_volume_required";
   }
   if(ok && InpMaxLot > 0.0 && volume > InpMaxLot)
   {
      ok = false;
      reason = "volume_exceeds_max_lot";
   }
   string response = BaseResponse(command_id, command_type, deployment_id, ok, ok ? "OK" : "REJECTED", reason);
   response += ",\"payload\":{";
   response += "\"would_send\":" + (ok ? "true" : "false") + ",";
   response += "\"validated_symbol\":" + JsonString(symbol) + ",";
   response += "\"validated_volume\":" + DoubleToString(volume, 2) + ",";
   response += "\"risk_gate\":" + JsonString(ok ? "PASS" : "FAIL");
   response += "}}";
   return response;
}

void ProcessRequestFile(const string file_name)
{
   string request_path = JoinPath(InboxDir(), file_name);
   string request = ReadTextFile(request_path);
   if(StringLen(request) == 0)
      return;

   string command_id = ExtractString(request, "command_id", file_name);
   string command_type = ExtractString(request, "command_type", "");
   string deployment_id = ExtractString(request, "deployment_id", "");
   string idempotency_key = ExtractString(request, "idempotency_key", "");
   long expected_login = ExtractLong(request, "account_login_expected", 0);

   string response = "";
   if(SeenIdempotencyKey(idempotency_key))
   {
      response = BaseResponse(command_id, command_type, deployment_id, false, "DUPLICATE", "duplicate_command");
      response += ",\"duplicate\":true,\"payload\":{}}";
   }
   else if(command_type == "GET_ACCOUNT" || command_type == "HEARTBEAT")
   {
      response = HandleGetAccount(command_id, command_type, deployment_id, expected_login);
      RememberIdempotencyKey(idempotency_key);
   }
   else if(command_type == "PLACE_ORDER_DRY_RUN")
   {
      response = HandleDryRun(request, command_id, command_type, deployment_id, expected_login);
      RememberIdempotencyKey(idempotency_key);
   }
   else
   {
      response = BaseResponse(command_id, command_type, deployment_id, false, "UNSUPPORTED_COMMAND", "unsupported_command");
      response += ",\"payload\":{}}";
   }

   WriteTextFile(JoinPath(OutboxDir(), command_id + ".json"), response);
   WriteTextFile(JoinPath(ProcessedDir(), file_name), request);
   FileDelete(request_path);
}

void WriteHeartbeat()
{
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   bool connected = (bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   string json = "{";
   json += "\"schema_version\":1,";
   json += "\"slot_id\":" + JsonString(InpSlotId) + ",";
   json += "\"bridge_id\":" + JsonString("spider_bridge_" + InpSlotId) + ",";
   json += "\"bridge_version\":\"0.1.0\",";
   json += "\"protocol_version\":1,";
   json += "\"bridge_ready\":true,";
   json += "\"terminal_connected\":" + (connected ? "true" : "false") + ",";
   json += "\"trade_allowed\":" + ((bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED) ? "true" : "false") + ",";
   json += "\"account_login\":" + (string)login + ",";
   json += "\"server\":" + JsonString(server) + ",";
   json += "\"last_seen_ms\":" + (string)GetTickCount64();
   json += "}";
   WriteTextFile(JoinPath(HeartbeatDir(), "bridge_status.json"), json);
}

void ProcessInbox()
{
   string file_name = "";
   long handle = FileFindFirst(JoinPath(InboxDir(), "*.json"), file_name);
   if(handle == INVALID_HANDLE)
      return;
   do
   {
      ProcessRequestFile(file_name);
   }
   while(FileFindNext(handle, file_name));
   FileFindClose(handle);
}

int OnInit()
{
   EnsureBridgeFolders();
   EventSetTimer(MathMax(1, InpTimerSec));
   WriteHeartbeat();
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}

void OnTimer()
{
   WriteHeartbeat();
   ProcessInbox();
}
