#property strict
#property version   "1.000"
#property description "CNTX minimal file bridge. Heartbeat, state, market data, and trade execution."

input string InpBridgeId = "runner-win-test-01_slot_10";
input int    InpPollMs = 250;
input int    InpHeartbeatSec = 1;

string g_root;
string g_requests;
string g_responses;
string g_bridge_id;
ulong  g_last_heartbeat_ms = 0;
string g_processed_requests[64];
int    g_processed_cursor = 0;

string CleanBridgeId(string value)
{
   while(StringLen(value) > 0)
   {
      int ch = StringGetCharacter(value, 0);
      if(ch > 32)
         break;
      value = StringSubstr(value, 1);
   }
   while(StringLen(value) > 0)
   {
      int last = StringLen(value) - 1;
      int ch = StringGetCharacter(value, last);
      if(ch > 32)
         break;
      value = StringSubstr(value, 0, last);
   }
   return value;
}

string PathJoin(const string a, const string b)
{
   if(StringLen(a) == 0) return b;
   if(StringSubstr(a, StringLen(a) - 1, 1) == "\\") return a + b;
   return a + "\\" + b;
}

string JsonEscape(string value)
{
   StringReplace(value, "\\", "\\\\");
   StringReplace(value, "\"", "\\\"");
   StringReplace(value, "\r", "\\r");
   StringReplace(value, "\n", "\\n");
   StringReplace(value, "\t", "\\t");
   return value;
}

string BoolJson(const bool value)
{
   return value ? "true" : "false";
}

bool EnsureFolder(const string path)
{
   ResetLastError();
   if(FolderCreate(path))
      return true;
   int err = GetLastError();
   if(err != 0)
      Print("CNTX EA Bridge folder ensure result path=", path, " err=", err);
   return true;
}

void EnsureBridgeFolders()
{
   EnsureFolder("CNTXBridge");
   g_root = PathJoin("CNTXBridge", g_bridge_id);
   g_requests = PathJoin(g_root, "requests");
   g_responses = PathJoin(g_root, "responses");
   EnsureFolder(g_root);
   EnsureFolder(g_requests);
   EnsureFolder(g_responses);
}

string ReadTextFile(const string path)
{
   int flags = FILE_READ | FILE_TXT | FILE_ANSI | FILE_SHARE_READ | FILE_SHARE_WRITE;
   int handle = FileOpen(path, flags);
   if(handle == INVALID_HANDLE)
      return "";
   string data = "";
   while(!FileIsEnding(handle))
   {
      string part = FileReadString(handle);
      if(StringLen(data) > 0)
         data += "\n";
      data += part;
   }
   FileClose(handle);
   return data;
}

bool WriteTextFile(const string path, const string data)
{
   int flags = FILE_WRITE | FILE_TXT | FILE_ANSI | FILE_SHARE_READ | FILE_SHARE_WRITE;
   ResetLastError();
   int handle = FileOpen(path, flags);
   if(handle == INVALID_HANDLE)
   {
      Print("CNTX EA Bridge file open failed path=", path, " err=", GetLastError());
      return false;
   }
   FileWriteString(handle, data);
   FileFlush(handle);
   FileClose(handle);
   return true;
}

bool SeenRequestId(const string request_id)
{
   if(StringLen(request_id) <= 0)
      return false;
   for(int i = 0; i < ArraySize(g_processed_requests); i++)
      if(g_processed_requests[i] == request_id)
         return true;
   return false;
}

void RememberRequestId(const string request_id)
{
   if(StringLen(request_id) <= 0)
      return;
   g_processed_requests[g_processed_cursor % ArraySize(g_processed_requests)] = request_id;
   g_processed_cursor++;
}

string JsonStringValue(const string json, const string key, const string fallback = "")
{
   string needle = "\"" + key + "\"";
   int pos = StringFind(json, needle);
   if(pos < 0)
      return fallback;
   pos = StringFind(json, ":", pos + StringLen(needle));
   if(pos < 0)
      return fallback;
   pos++;
   while(pos < StringLen(json))
   {
      string ch = StringSubstr(json, pos, 1);
      if(ch != " " && ch != "\t" && ch != "\r" && ch != "\n")
         break;
      pos++;
   }
   if(pos >= StringLen(json) || StringSubstr(json, pos, 1) != "\"")
      return fallback;
   pos++;
   string out = "";
   while(pos < StringLen(json))
   {
      string ch = StringSubstr(json, pos, 1);
      if(ch == "\\")
      {
         if(pos + 1 < StringLen(json))
         {
            out += StringSubstr(json, pos + 1, 1);
            pos += 2;
            continue;
         }
      }
      if(ch == "\"")
         return out;
      out += ch;
      pos++;
   }
   return fallback;
}

double JsonNumberValue(const string json, const string key, const double fallback = 0.0)
{
   string needle = "\"" + key + "\"";
   int pos = StringFind(json, needle);
   if(pos < 0)
      return fallback;
   pos = StringFind(json, ":", pos + StringLen(needle));
   if(pos < 0)
      return fallback;
   pos++;
   while(pos < StringLen(json))
   {
      string ch = StringSubstr(json, pos, 1);
      if(ch != " " && ch != "\t" && ch != "\r" && ch != "\n" && ch != "\"")
         break;
      pos++;
   }
   string out = "";
   while(pos < StringLen(json))
   {
      string ch = StringSubstr(json, pos, 1);
      if(StringFind("0123456789+-.eE", ch) < 0)
         break;
      out += ch;
      pos++;
   }
   if(StringLen(out) <= 0)
      return fallback;
   return StringToDouble(out);
}

long JsonLongValue(const string json, const string key, const long fallback = 0)
{
   return (long)JsonNumberValue(json, key, (double)fallback);
}

bool JsonBoolValue(const string json, const string key, const bool fallback = false)
{
   string needle = "\"" + key + "\"";
   int pos = StringFind(json, needle);
   if(pos < 0)
      return fallback;
   pos = StringFind(json, ":", pos + StringLen(needle));
   if(pos < 0)
      return fallback;
   pos++;
   while(pos < StringLen(json))
   {
      string ch = StringSubstr(json, pos, 1);
      if(ch != " " && ch != "\t" && ch != "\r" && ch != "\n" && ch != "\"")
         break;
      pos++;
   }
   string token = "";
   while(pos < StringLen(json))
   {
      string ch = StringSubstr(json, pos, 1);
      if(StringFind("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_", ch) < 0)
         break;
      token += ch;
      pos++;
   }
   StringToLower(token);
   if(token == "true" || token == "1" || token == "yes" || token == "on")
      return true;
   if(token == "false" || token == "0" || token == "no" || token == "off")
      return false;
   return fallback;
}

string AccountSnapshotJson()
{
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   string currency = AccountInfoString(ACCOUNT_CURRENCY);
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double margin_free = AccountInfoDouble(ACCOUNT_MARGIN_FREE);
   bool connected = (bool)TerminalInfoInteger(TERMINAL_CONNECTED);
   bool trade_allowed_terminal = (bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED);
   bool trade_allowed_mql = (bool)MQLInfoInteger(MQL_TRADE_ALLOWED);

   return "{"
      + "\"login\":" + IntegerToString(login) + ","
      + "\"server\":\"" + JsonEscape(server) + "\","
      + "\"currency\":\"" + JsonEscape(currency) + "\","
      + "\"balance\":" + DoubleToString(balance, 2) + ","
      + "\"equity\":" + DoubleToString(equity, 2) + ","
      + "\"free_margin\":" + DoubleToString(margin_free, 2) + ","
      + "\"terminal_connected\":" + BoolJson(connected) + ","
      + "\"terminal_trade_allowed\":" + BoolJson(trade_allowed_terminal) + ","
      + "\"mql_trade_allowed\":" + BoolJson(trade_allowed_mql)
      + "}";
}

string PositionsSnapshotJson()
{
   string out = "[";
   for(int i = 0; i < PositionsTotal(); i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket))
         continue;
      long type = PositionGetInteger(POSITION_TYPE);
      if(out != "[")
         out += ",";
      out += "{"
         + "\"ticket\":" + IntegerToString((long)ticket) + ","
         + "\"position_id\":" + IntegerToString((long)ticket) + ","
         + "\"position\":" + IntegerToString((long)ticket) + ","
         + "\"identifier\":" + IntegerToString((long)PositionGetInteger(POSITION_IDENTIFIER)) + ","
         + "\"symbol\":\"" + JsonEscape(PositionGetString(POSITION_SYMBOL)) + "\","
         + "\"type\":" + IntegerToString(type) + ","
         + "\"side\":\"" + (type == POSITION_TYPE_BUY ? "BUY" : "SELL") + "\","
         + "\"volume\":" + DoubleToString(PositionGetDouble(POSITION_VOLUME), 2) + ","
         + "\"price_open\":" + DoubleToString(PositionGetDouble(POSITION_PRICE_OPEN), 8) + ","
         + "\"price_current\":" + DoubleToString(PositionGetDouble(POSITION_PRICE_CURRENT), 8) + ","
         + "\"sl\":" + DoubleToString(PositionGetDouble(POSITION_SL), 8) + ","
         + "\"tp\":" + DoubleToString(PositionGetDouble(POSITION_TP), 8) + ","
         + "\"profit\":" + DoubleToString(PositionGetDouble(POSITION_PROFIT), 2) + ","
         + "\"magic\":" + IntegerToString((long)PositionGetInteger(POSITION_MAGIC))
         + "}";
   }
   return out + "]";
}

string OrderTypeLabel(const long type)
{
   if(type == ORDER_TYPE_BUY_LIMIT) return "BUY_LIMIT";
   if(type == ORDER_TYPE_SELL_LIMIT) return "SELL_LIMIT";
   if(type == ORDER_TYPE_BUY_STOP) return "BUY_STOP";
   if(type == ORDER_TYPE_SELL_STOP) return "SELL_STOP";
   if(type == ORDER_TYPE_BUY_STOP_LIMIT) return "BUY_STOP_LIMIT";
   if(type == ORDER_TYPE_SELL_STOP_LIMIT) return "SELL_STOP_LIMIT";
   if(type == ORDER_TYPE_BUY) return "BUY";
   if(type == ORDER_TYPE_SELL) return "SELL";
   return IntegerToString(type);
}

string OrdersSnapshotJson()
{
   string out = "[";
   for(int i = 0; i < OrdersTotal(); i++)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0 || !OrderSelect(ticket))
         continue;
      long type = OrderGetInteger(ORDER_TYPE);
      if(out != "[")
         out += ",";
      out += "{"
         + "\"ticket\":" + IntegerToString((long)ticket) + ","
         + "\"order\":" + IntegerToString((long)ticket) + ","
         + "\"symbol\":\"" + JsonEscape(OrderGetString(ORDER_SYMBOL)) + "\","
         + "\"type\":" + IntegerToString(type) + ","
         + "\"order_type\":\"" + JsonEscape(OrderTypeLabel(type)) + "\","
         + "\"volume_initial\":" + DoubleToString(OrderGetDouble(ORDER_VOLUME_INITIAL), 2) + ","
         + "\"volume_current\":" + DoubleToString(OrderGetDouble(ORDER_VOLUME_CURRENT), 2) + ","
         + "\"price_open\":" + DoubleToString(OrderGetDouble(ORDER_PRICE_OPEN), 8) + ","
         + "\"sl\":" + DoubleToString(OrderGetDouble(ORDER_SL), 8) + ","
         + "\"tp\":" + DoubleToString(OrderGetDouble(ORDER_TP), 8) + ","
         + "\"magic\":" + IntegerToString((long)OrderGetInteger(ORDER_MAGIC))
         + "}";
   }
   return out + "]";
}

string ResponseJson(const string request_id, const string command_type, const bool accepted, const string reason, const string payload_json)
{
   return "{"
      + "\"request_id\":\"" + JsonEscape(request_id) + "\","
      + "\"bridge_id\":\"" + JsonEscape(g_bridge_id) + "\","
      + "\"accepted\":" + BoolJson(accepted) + ","
      + "\"reason\":\"" + JsonEscape(reason) + "\","
      + "\"command_type\":\"" + JsonEscape(command_type) + "\","
      + "\"created_at\":" + IntegerToString((long)TimeLocal()) + ","
      + "\"payload\":" + payload_json
      + "}";
}

string TradeResultJson(const MqlTradeResult &result)
{
   return "{"
      + "\"retcode\":" + IntegerToString((long)result.retcode) + ","
      + "\"deal\":" + IntegerToString((long)result.deal) + ","
      + "\"order\":" + IntegerToString((long)result.order) + ","
      + "\"volume\":" + DoubleToString(result.volume, 2) + ","
      + "\"price\":" + DoubleToString(result.price, 8) + ","
      + "\"bid\":" + DoubleToString(result.bid, 8) + ","
      + "\"ask\":" + DoubleToString(result.ask, 8) + ","
      + "\"comment\":\"" + JsonEscape(result.comment) + "\""
      + "}";
}

bool TradeRetcodeAccepted(const uint retcode)
{
   return retcode == TRADE_RETCODE_DONE
      || retcode == TRADE_RETCODE_PLACED
      || retcode == TRADE_RETCODE_DONE_PARTIAL;
}

bool CheckRetcodeAccepted(const uint retcode) { return retcode == 0 || TradeRetcodeAccepted(retcode); }

string TradeCheckJson(const MqlTradeCheckResult &check)
{
   return "{"
      + "\"retcode\":" + IntegerToString((long)check.retcode) + ","
      + "\"balance\":" + DoubleToString(check.balance, 2) + ","
      + "\"equity\":" + DoubleToString(check.equity, 2) + ","
      + "\"margin\":" + DoubleToString(check.margin, 2) + ","
      + "\"margin_free\":" + DoubleToString(check.margin_free, 2) + ","
      + "\"comment\":\"" + JsonEscape(check.comment) + "\""
      + "}";
}

ENUM_ORDER_TYPE_FILLING ResolveFillingMode(const string symbol)
{
   long filling = SymbolInfoInteger(symbol, SYMBOL_FILLING_MODE);
   long execution = SymbolInfoInteger(symbol, SYMBOL_TRADE_EXEMODE);
   if((filling & SYMBOL_FILLING_FOK) == SYMBOL_FILLING_FOK)
      return ORDER_FILLING_FOK;
   if((filling & SYMBOL_FILLING_IOC) == SYMBOL_FILLING_IOC)
      return ORDER_FILLING_IOC;
   if(execution != SYMBOL_TRADE_EXECUTION_MARKET)
      return ORDER_FILLING_RETURN;
   return ORDER_FILLING_FOK;
}

ulong LatestPositionTicket(const string symbol, const long magic)
{
   ulong best = 0;
   datetime best_time = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0 || !PositionSelectByTicket(ticket))
         continue;
      if(PositionGetString(POSITION_SYMBOL) != symbol)
         continue;
      if(magic > 0 && PositionGetInteger(POSITION_MAGIC) != magic)
         continue;
      datetime t = (datetime)PositionGetInteger(POSITION_TIME);
      if(t >= best_time)
      {
         best_time = t;
         best = ticket;
      }
   }
   return best;
}

bool WaitValidTick(const string symbol, MqlTick &tick)
{
   SymbolSelect(symbol, true);
   for(int i = 0; i < 30; i++)
   {
      if(SymbolInfoTick(symbol, tick) && tick.bid > 0.0 && tick.ask > 0.0)
         return true;
      Sleep(100);
   }
   return false;
}

string UpperText(string value)
{
   StringToUpper(value);
   return value;
}

bool IsGoldSymbol(const string symbol)
{
   string upper = UpperText(symbol);
   return StringFind(upper, "XAUUSD") == 0 || StringFind(upper, "GOLD") == 0;
}

string ResolveTradeSymbol(const string requested_symbol)
{
   if(StringLen(requested_symbol) > 0 && SymbolSelect(requested_symbol, true))
      return requested_symbol;
   if(!IsGoldSymbol(requested_symbol))
      return "";
   if(IsGoldSymbol(_Symbol) && SymbolSelect(_Symbol, true))
      return _Symbol;
   int total = SymbolsTotal(false);
   for(int i = 0; i < total; i++)
   {
      string candidate = SymbolName(i, false);
      if(IsGoldSymbol(candidate) && SymbolSelect(candidate, true))
         return candidate;
   }
   return "";
}

ENUM_TIMEFRAMES ResolveTimeframe(string value)
{
   StringToUpper(value);
   if(value == "M1") return PERIOD_M1;
   if(value == "M2") return PERIOD_M2;
   if(value == "M3") return PERIOD_M3;
   if(value == "M4") return PERIOD_M4;
   if(value == "M5") return PERIOD_M5;
   if(value == "M6") return PERIOD_M6;
   if(value == "M10") return PERIOD_M10;
   if(value == "M12") return PERIOD_M12;
   if(value == "M15") return PERIOD_M15;
   if(value == "M20") return PERIOD_M20;
   if(value == "M30") return PERIOD_M30;
   if(value == "H1") return PERIOD_H1;
   if(value == "H2") return PERIOD_H2;
   if(value == "H3") return PERIOD_H3;
   if(value == "H4") return PERIOD_H4;
   if(value == "H6") return PERIOD_H6;
   if(value == "H8") return PERIOD_H8;
   if(value == "H12") return PERIOD_H12;
   if(value == "D1") return PERIOD_D1;
   if(value == "W1") return PERIOD_W1;
   if(value == "MN1") return PERIOD_MN1;
   return PERIOD_M15;
}

bool HandleGetRates(const string json, string &reason, string &payload)
{
   string requested_symbol = JsonStringValue(json, "symbol", "");
   string symbol = ResolveTradeSymbol(requested_symbol);
   string timeframe = JsonStringValue(json, "timeframe", JsonStringValue(json, "tf", "M15"));
   int count = (int)JsonLongValue(json, "count", 100);
   if(count <= 0)
      count = 100;
   if(count > 5000)
      count = 5000;

   if(StringLen(requested_symbol) <= 0)
   {
      reason = "missing_symbol";
      payload = "{}";
      return false;
   }
   if(StringLen(symbol) <= 0)
   {
      reason = IsGoldSymbol(requested_symbol) ? "broker_symbol_not_mapped" : "symbol_not_found";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"chart_symbol\":\"" + JsonEscape(_Symbol) + "\",\"server\":\"" + JsonEscape(AccountInfoString(ACCOUNT_SERVER)) + "\"}";
      return false;
   }

   MqlRates rates[];
   ResetLastError();
   int copied = CopyRates(symbol, ResolveTimeframe(timeframe), 0, count, rates);
   if(copied <= 0)
   {
      reason = "copy_rates_failed";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"error\":" + IntegerToString(GetLastError()) + "}";
      return false;
   }

   bool reverse = copied > 1 && rates[0].time > rates[copied - 1].time;
   string out = "[";
   for(int n = 0; n < copied; n++)
   {
      int i = reverse ? copied - 1 - n : n;
      if(out != "[")
         out += ",";
      out += "{"
         + "\"time\":" + IntegerToString((long)rates[i].time) + ","
         + "\"open\":" + DoubleToString(rates[i].open, 8) + ","
         + "\"high\":" + DoubleToString(rates[i].high, 8) + ","
         + "\"low\":" + DoubleToString(rates[i].low, 8) + ","
         + "\"close\":" + DoubleToString(rates[i].close, 8) + ","
         + "\"tick_volume\":" + IntegerToString((long)rates[i].tick_volume) + ","
         + "\"spread\":" + IntegerToString((long)rates[i].spread) + ","
         + "\"real_volume\":" + IntegerToString((long)rates[i].real_volume)
         + "}";
   }
   out += "]";
   payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"timeframe\":\"" + JsonEscape(timeframe) + "\",\"count\":" + IntegerToString(copied) + ",\"rates\":" + out + "}";
   reason = "ok";
   return true;
}

bool HandleGetTick(const string json, string &reason, string &payload)
{
   string requested_symbol = JsonStringValue(json, "symbol", "");
   string symbol = ResolveTradeSymbol(requested_symbol);
   if(StringLen(requested_symbol) <= 0)
   {
      reason = "missing_symbol";
      payload = "{}";
      return false;
   }
   if(StringLen(symbol) <= 0)
   {
      reason = IsGoldSymbol(requested_symbol) ? "broker_symbol_not_mapped" : "symbol_not_found";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"chart_symbol\":\"" + JsonEscape(_Symbol) + "\"}";
      return false;
   }
   MqlTick tick;
   if(!WaitValidTick(symbol, tick))
   {
      reason = "no_valid_tick";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\"}";
      return false;
   }
   payload = "{"
      + "\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\","
      + "\"symbol\":\"" + JsonEscape(symbol) + "\","
      + "\"time\":" + IntegerToString((long)tick.time) + ","
      + "\"bid\":" + DoubleToString(tick.bid, 8) + ","
      + "\"ask\":" + DoubleToString(tick.ask, 8) + ","
      + "\"last\":" + DoubleToString(tick.last, 8) + ","
      + "\"volume\":" + DoubleToString(tick.volume, 2)
      + "}";
   reason = "ok";
   return true;
}

bool HandleSymbolInfo(const string json, string &reason, string &payload)
{
   string requested_symbol = JsonStringValue(json, "symbol", "");
   string symbol = ResolveTradeSymbol(requested_symbol);
   if(StringLen(requested_symbol) <= 0)
   {
      reason = "missing_symbol";
      payload = "{}";
      return false;
   }
   if(StringLen(symbol) <= 0)
   {
      reason = IsGoldSymbol(requested_symbol) ? "broker_symbol_not_mapped" : "symbol_not_found";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"chart_symbol\":\"" + JsonEscape(_Symbol) + "\"}";
      return false;
   }
   payload = "{"
      + "\"name\":\"" + JsonEscape(symbol) + "\","
      + "\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\","
      + "\"digits\":" + IntegerToString((int)SymbolInfoInteger(symbol, SYMBOL_DIGITS)) + ","
      + "\"point\":" + DoubleToString(SymbolInfoDouble(symbol, SYMBOL_POINT), 10) + ","
      + "\"trade_tick_size\":" + DoubleToString(SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_SIZE), 10) + ","
      + "\"trade_tick_value\":" + DoubleToString(SymbolInfoDouble(symbol, SYMBOL_TRADE_TICK_VALUE), 10) + ","
      + "\"volume_min\":" + DoubleToString(SymbolInfoDouble(symbol, SYMBOL_VOLUME_MIN), 2) + ","
      + "\"volume_max\":" + DoubleToString(SymbolInfoDouble(symbol, SYMBOL_VOLUME_MAX), 2) + ","
      + "\"volume_step\":" + DoubleToString(SymbolInfoDouble(symbol, SYMBOL_VOLUME_STEP), 2) + ","
      + "\"spread\":" + IntegerToString((int)SymbolInfoInteger(symbol, SYMBOL_SPREAD)) + ","
      + "\"trade_mode\":" + IntegerToString((int)SymbolInfoInteger(symbol, SYMBOL_TRADE_MODE))
      + "}";
   reason = "ok";
   return true;
}

bool IsDistanceUnit(string unit)
{
   StringToLower(unit);
   return unit == "price_distance" || unit == "distance" || unit == "points" || unit == "point";
}

double StopPrice(const string side, const double entry_price, const double raw, const bool is_sl, string unit, const double point)
{
   if(raw <= 0.0)
      return 0.0;
   StringToLower(unit);
   if(!IsDistanceUnit(unit))
      return raw;
   double distance = (unit == "points" || unit == "point") ? raw * point : raw;
   if(side == "BUY")
      return is_sl ? entry_price - distance : entry_price + distance;
   return is_sl ? entry_price + distance : entry_price - distance;
}

string TradePreflightJson(const MqlTick &tick, const double point, const int digits, const int stops_level, const int freeze_level)
{
   double spread_points = point > 0.0 ? (tick.ask - tick.bid) / point : 0.0;
   return "{"
      + "\"bid\":" + DoubleToString(tick.bid, 8) + ","
      + "\"ask\":" + DoubleToString(tick.ask, 8) + ","
      + "\"spread_points\":" + DoubleToString(spread_points, 1) + ","
      + "\"point\":" + DoubleToString(point, 10) + ","
      + "\"digits\":" + IntegerToString(digits) + ","
      + "\"stops_level\":" + IntegerToString(stops_level) + ","
      + "\"freeze_level\":" + IntegerToString(freeze_level)
      + "}";
}

bool StopsAreValid(const string side, const double sl, const double tp, const MqlTick &tick, const double point, const int stops_level)
{
   double min_distance = (double)stops_level * point;
   if(min_distance <= 0.0)
      min_distance = point;
   if(side == "BUY")
   {
      if(sl > 0.0 && tick.bid - sl < min_distance) return false;
      if(tp > 0.0 && tp - tick.ask < min_distance) return false;
   }
   else
   {
      if(sl > 0.0 && sl - tick.ask < min_distance) return false;
      if(tp > 0.0 && tick.bid - tp < min_distance) return false;
   }
   return true;
}

bool PendingStopsAreValid(const string side, const double entry_price, const double sl, const double tp, const double point, const int stops_level)
{
   double min_distance = (double)stops_level * point;
   if(min_distance <= 0.0)
      min_distance = point;
   if(side == "BUY")
   {
      if(sl > 0.0 && entry_price - sl < min_distance) return false;
      if(tp > 0.0 && tp - entry_price < min_distance) return false;
   }
   else
   {
      if(sl > 0.0 && sl - entry_price < min_distance) return false;
      if(tp > 0.0 && entry_price - tp < min_distance) return false;
   }
   return true;
}

bool PendingLimitPriceIsValid(const string side, const double limit_price, const MqlTick &tick, const double point, const int stops_level, const int freeze_level)
{
   double min_distance = (double)MathMax(stops_level, freeze_level) * point;
   if(min_distance <= 0.0)
      min_distance = point;
   if(side == "BUY")
      return limit_price < tick.ask && (tick.ask - limit_price) >= min_distance;
   if(side == "SELL")
      return limit_price > tick.bid && (limit_price - tick.bid) >= min_distance;
   return false;
}

bool ContractUsesPriceDistanceSltp(const string json)
{
   long version = JsonLongValue(json, "runner_order_contract_version", 0);
   string unit = JsonStringValue(json, "sl_tp_unit", JsonStringValue(json, "legacy_sltp_aliases_unit", ""));
   StringToLower(unit);
   if(unit == "price_distance" || unit == "distance")
      return true;
   return version >= 3 && JsonBoolValue(json, "legacy_sltp_aliases_are_distances", false);
}

double FirstPositiveNumber4(const string json, const string key1, const string key2, const string key3, const string key4)
{
   double value = JsonNumberValue(json, key1, 0.0);
   if(value > 0.0) return value;
   value = JsonNumberValue(json, key2, 0.0);
   if(value > 0.0) return value;
   value = JsonNumberValue(json, key3, 0.0);
   if(value > 0.0) return value;
   value = JsonNumberValue(json, key4, 0.0);
   if(value > 0.0) return value;
   return 0.0;
}

double StopLossInput(const string json, const bool distance_unit)
{
   if(distance_unit)
      return FirstPositiveNumber4(json, "sl_distance", "stop_loss", "sl", "sl_price");
   return FirstPositiveNumber4(json, "sl_price", "stop_loss", "stop_loss_price", "sl");
}

double TakeProfitInput(const string json, const bool distance_unit)
{
   if(distance_unit)
      return FirstPositiveNumber4(json, "tp_distance", "take_profit", "tp", "tp_price");
   return FirstPositiveNumber4(json, "tp_price", "take_profit", "take_profit_price", "tp");
}

string OrderPreflightLogJson(
   const string command_id,
   const string symbol,
   const string side,
   const string entry_type,
   const string order_type,
   const long contract_version,
   const string sl_tp_unit,
   const double entry_reference_price,
   const double limit_price,
   const double sl_distance,
   const double tp_distance,
   const double final_sl_abs,
   const double final_tp_abs,
   const double volume,
   const long magic,
   const string json
)
{
   return "{"
      + "\"command_id\":\"" + JsonEscape(command_id) + "\","
      + "\"account_login\":" + IntegerToString((long)AccountInfoInteger(ACCOUNT_LOGIN)) + ","
      + "\"symbol\":\"" + JsonEscape(symbol) + "\","
      + "\"side\":\"" + JsonEscape(side) + "\","
      + "\"entry_type\":\"" + JsonEscape(entry_type) + "\","
      + "\"order_type\":\"" + JsonEscape(order_type) + "\","
      + "\"runner_order_contract_version\":" + IntegerToString(contract_version) + ","
      + "\"sl_tp_unit\":\"" + JsonEscape(sl_tp_unit) + "\","
      + "\"entry_reference_price\":" + DoubleToString(entry_reference_price, 8) + ","
      + "\"limit_price\":" + DoubleToString(limit_price, 8) + ","
      + "\"sl_distance\":" + DoubleToString(sl_distance, 8) + ","
      + "\"tp_distance\":" + DoubleToString(tp_distance, 8) + ","
      + "\"final_sl_abs\":" + DoubleToString(final_sl_abs, 8) + ","
      + "\"final_tp_abs\":" + DoubleToString(final_tp_abs, 8) + ","
      + "\"volume\":" + DoubleToString(volume, 2) + ","
      + "\"magic\":" + IntegerToString(magic) + ","
      + "\"signal_id\":\"" + JsonEscape(JsonStringValue(json, "signal_id", "")) + "\","
      + "\"bot_code\":\"" + JsonEscape(JsonStringValue(json, "bot_code", "")) + "\","
      + "\"strategy_code\":\"" + JsonEscape(JsonStringValue(json, "strategy_code", JsonStringValue(json, "strategy_id", ""))) + "\","
      + "\"signal_role\":\"" + JsonEscape(JsonStringValue(json, "signal_role", "")) + "\""
      + "}";
}

bool HandlePlaceOrder(const string json, string &reason, string &payload)
{
   string requested_symbol = JsonStringValue(json, "symbol", "");
   string symbol = ResolveTradeSymbol(requested_symbol);
   string side = JsonStringValue(json, "side", JsonStringValue(json, "type", ""));
   StringToUpper(side);
   string order_type_text = JsonStringValue(json, "order_type", "");
   StringToUpper(order_type_text);
   string entry_type = JsonStringValue(json, "entry_type", "market");
   StringToLower(entry_type);
   if(StringLen(side) <= 0)
   {
      if(order_type_text == "BUY_LIMIT")
         side = "BUY";
      else if(order_type_text == "SELL_LIMIT")
         side = "SELL";
   }
   bool pending_limit = entry_type == "limit"
      || entry_type == "pending_limit"
      || entry_type == "buy_limit"
      || entry_type == "sell_limit"
      || JsonBoolValue(json, "pending_order", false)
      || order_type_text == "BUY_LIMIT"
      || order_type_text == "SELL_LIMIT";
   double volume = JsonNumberValue(json, "volume", JsonNumberValue(json, "lot", 0.0));
   bool distance_sltp = ContractUsesPriceDistanceSltp(json);
   double sl = StopLossInput(json, distance_sltp);
   double tp = TakeProfitInput(json, distance_sltp);
   string stop_unit = distance_sltp ? "price_distance" : JsonStringValue(json, "trading_unit", JsonStringValue(json, "unit", "price"));
   string sl_tp_unit = distance_sltp ? "price_distance" : stop_unit;
   double sl_distance = distance_sltp ? sl : 0.0;
   double tp_distance = distance_sltp ? tp : 0.0;
   long magic = JsonLongValue(json, "magic", 0);
   int deviation = (int)JsonLongValue(json, "deviation", 20);
   string comment = JsonStringValue(json, "comment", "CNTX_EABridge");
   string command_id = JsonStringValue(json, "command_id", JsonStringValue(json, "idempotency_key", ""));
   long contract_version = JsonLongValue(json, "runner_order_contract_version", 0);

   if(StringLen(requested_symbol) <= 0)
   {
      reason = "missing_symbol";
      payload = "{}";
      return false;
   }
   if(StringLen(symbol) <= 0)
   {
      reason = IsGoldSymbol(requested_symbol) ? "broker_symbol_not_mapped" : "symbol_not_found";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"chart_symbol\":\"" + JsonEscape(_Symbol) + "\",\"server\":\"" + JsonEscape(AccountInfoString(ACCOUNT_SERVER)) + "\"}";
      return false;
   }
   if(volume <= 0.0)
   {
      reason = "missing_volume";
      payload = "{}";
      return false;
   }
   if(side != "BUY" && side != "SELL")
   {
      reason = "unsupported_side";
      payload = "{}";
      return false;
   }
    MqlTick tick;
    if(!WaitValidTick(symbol, tick))
    {
       reason = "no_valid_tick";
       payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"preflight\":" + TradePreflightJson(tick, 0.0, 0, 0, 0) + "}";
       return false;
    }
    double point = SymbolInfoDouble(symbol, SYMBOL_POINT);
    int digits = (int)SymbolInfoInteger(symbol, SYMBOL_DIGITS);
    int stops_level = (int)SymbolInfoInteger(symbol, SYMBOL_TRADE_STOPS_LEVEL);
    int freeze_level = (int)SymbolInfoInteger(symbol, SYMBOL_TRADE_FREEZE_LEVEL);
    double limit_price = 0.0;
    string pending_order_type_label = side == "BUY" ? "BUY_LIMIT" : "SELL_LIMIT";
    if(pending_limit)
    {
       limit_price = JsonNumberValue(json, "limit_price", JsonNumberValue(json, "price", JsonNumberValue(json, "entry_price", 0.0)));
       if(limit_price <= 0.0)
       {
          reason = "missing_limit_price";
          payload = "{\"entry_type\":\"limit\",\"order_type\":\"" + pending_order_type_label + "\",\"pending_order\":true}";
          return false;
       }
       long order_mode = SymbolInfoInteger(symbol, SYMBOL_ORDER_MODE);
       if(order_mode > 0 && (order_mode & SYMBOL_ORDER_LIMIT) != SYMBOL_ORDER_LIMIT)
       {
          reason = "pending_limit_orders_not_supported";
          payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"entry_type\":\"limit\",\"order_type\":\"" + pending_order_type_label + "\",\"pending_order\":true,\"limit_price\":" + DoubleToString(limit_price, digits) + "}";
          return false;
       }
       if(!PendingLimitPriceIsValid(side, limit_price, tick, point, stops_level, freeze_level))
       {
          reason = side == "BUY" ? "buy_limit_price_not_below_ask" : "sell_limit_price_not_above_bid";
          payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"entry_type\":\"limit\",\"order_type\":\"" + pending_order_type_label + "\",\"pending_order\":true,\"limit_price\":" + DoubleToString(limit_price, digits) + ",\"preflight\":" + TradePreflightJson(tick, point, digits, stops_level, freeze_level) + "}";
          return false;
       }
    }
    double entry_price = pending_limit ? limit_price : (side == "BUY" ? tick.ask : tick.bid);
    double explicit_entry = JsonNumberValue(json, "price", JsonNumberValue(json, "entry_price", 0.0));
    double entry_reference_price = explicit_entry > 0.0 ? explicit_entry : entry_price;
    if(pending_limit)
       entry_reference_price = limit_price;
    sl = NormalizeDouble(StopPrice(side, entry_reference_price, sl, true, stop_unit, point), digits);
    tp = NormalizeDouble(StopPrice(side, entry_reference_price, tp, false, stop_unit, point), digits);
    bool stops_valid = pending_limit
       ? PendingStopsAreValid(side, entry_price, sl, tp, point, stops_level)
       : StopsAreValid(side, sl, tp, tick, point, stops_level);
    if(!stops_valid)
    {
       reason = "invalid_stop_distance";
       payload = "{\"preflight\":" + TradePreflightJson(tick, point, digits, stops_level, freeze_level) + "}";
       return false;
    }

   Print("CNTX EA Bridge order_preflight ", OrderPreflightLogJson(
      command_id,
      symbol,
      side,
      pending_limit ? "limit" : "market",
      pending_limit ? pending_order_type_label : side,
      contract_version,
      sl_tp_unit,
      entry_reference_price,
      pending_limit ? limit_price : 0.0,
      sl_distance,
      tp_distance,
      sl,
      tp,
      volume,
      magic,
      json
   ));

    MqlTradeRequest request;
   MqlTradeResult result;
   ZeroMemory(request);
   ZeroMemory(result);
   request.action = pending_limit ? TRADE_ACTION_PENDING : TRADE_ACTION_DEAL;
    request.symbol = symbol;
    request.volume = volume;
    if(pending_limit)
       request.type = side == "BUY" ? ORDER_TYPE_BUY_LIMIT : ORDER_TYPE_SELL_LIMIT;
    else
       request.type = side == "BUY" ? ORDER_TYPE_BUY : ORDER_TYPE_SELL;
    request.price = entry_price;
   if(!pending_limit)
      request.deviation = deviation;
   request.magic = magic;
   request.comment = comment;
   request.type_time = ORDER_TIME_GTC;
   if(!pending_limit)
      request.type_filling = ResolveFillingMode(symbol);
   if(sl > 0.0) request.sl = sl;
   if(tp > 0.0) request.tp = tp;

   MqlTradeCheckResult check;
   ZeroMemory(check);
   bool check_ok = OrderCheck(request, check);
   if(!check_ok || !CheckRetcodeAccepted(check.retcode))
   {
      reason = check_ok ? "order_check_rejected" : "order_check_failed";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"check\":" + TradeCheckJson(check) + ",\"preflight\":" + TradePreflightJson(tick, point, digits, stops_level, freeze_level) + "}";
      return false;
   }

   bool sent = OrderSend(request, result);
   Print("CNTX EA Bridge order_result command_id=", command_id, " retcode=", result.retcode, " order=", result.order, " deal=", result.deal, " price_requested=", request.price, " sl=", request.sl, " tp=", request.tp, " pending_limit=", pending_limit, " ok=", (sent && TradeRetcodeAccepted(result.retcode)));
   ulong position_id = 0;
   if(!pending_limit && TradeRetcodeAccepted(result.retcode))
   {
      position_id = LatestPositionTicket(symbol, magic);
      if(position_id == 0 && result.order > 0)
         position_id = (ulong)result.order;
   }
    if(pending_limit)
       payload = "{\"result\":" + TradeResultJson(result) + ",\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"entry_type\":\"limit\",\"order_type\":\"" + pending_order_type_label + "\",\"pending_order\":true,\"limit_price\":" + DoubleToString(limit_price, digits) + ",\"sl_tp_unit\":\"" + JsonEscape(sl_tp_unit) + "\",\"sl_distance\":" + DoubleToString(sl_distance, 8) + ",\"tp_distance\":" + DoubleToString(tp_distance, 8) + ",\"final_sl_abs\":" + DoubleToString(sl, digits) + ",\"final_tp_abs\":" + DoubleToString(tp, digits) + ",\"order\":" + IntegerToString((long)result.order) + ",\"retcode\":" + IntegerToString((long)result.retcode) + ",\"preflight\":" + TradePreflightJson(tick, point, digits, stops_level, freeze_level) + "}";
    else
       payload = "{\"result\":" + TradeResultJson(result) + ",\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"symbol\":\"" + JsonEscape(symbol) + "\",\"entry_type\":\"market\",\"order_type\":\"" + side + "\",\"pending_order\":false,\"sl_tp_unit\":\"" + JsonEscape(sl_tp_unit) + "\",\"sl_distance\":" + DoubleToString(sl_distance, 8) + ",\"tp_distance\":" + DoubleToString(tp_distance, 8) + ",\"final_sl_abs\":" + DoubleToString(sl, digits) + ",\"final_tp_abs\":" + DoubleToString(tp, digits) + ",\"position_id\":" + IntegerToString((long)position_id) + ",\"position\":" + IntegerToString((long)position_id) + ",\"ticket\":" + IntegerToString((long)position_id) + ",\"retcode\":" + IntegerToString((long)result.retcode) + ",\"preflight\":" + TradePreflightJson(tick, point, digits, stops_level, freeze_level) + "}";
   if(!sent)
   {
      reason = "order_send_failed";
      return false;
   }
   reason = IntegerToString((long)result.retcode);
   return TradeRetcodeAccepted(result.retcode);
}

bool HandleCloseOrder(const string json, string &reason, string &payload)
{
   ulong ticket = (ulong)JsonLongValue(json, "ticket", JsonLongValue(json, "position", JsonLongValue(json, "position_id", JsonLongValue(json, "position_ticket", JsonLongValue(json, "mt5_position_id", 0)))));
   double volume_override = JsonNumberValue(json, "volume", 0.0);
   int deviation = (int)JsonLongValue(json, "deviation", 20);
   if(ticket == 0)
   {
      reason = "missing_position_ticket";
      payload = "{}";
      return false;
   }
   if(!PositionSelectByTicket(ticket))
   {
      reason = "position_not_found";
      payload = "{}";
      return false;
   }
   string symbol = PositionGetString(POSITION_SYMBOL);
   double volume = volume_override > 0.0 ? volume_override : PositionGetDouble(POSITION_VOLUME);
   long position_type = PositionGetInteger(POSITION_TYPE);
   SymbolSelect(symbol, true);
   MqlTick tick;
   if(!SymbolInfoTick(symbol, tick))
   {
      reason = "symbol_tick_unavailable";
      payload = "{}";
      return false;
   }

   MqlTradeRequest request;
   MqlTradeResult result;
   ZeroMemory(request);
   ZeroMemory(result);
   request.action = TRADE_ACTION_DEAL;
   request.position = ticket;
   request.symbol = symbol;
   request.volume = volume;
   request.type = position_type == POSITION_TYPE_BUY ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
   request.price = position_type == POSITION_TYPE_BUY ? tick.bid : tick.ask;
   request.deviation = deviation;
   request.comment = JsonStringValue(json, "comment", "CNTX_EABridge close");
   request.type_filling = ResolveFillingMode(symbol);

   MqlTradeCheckResult check;
   ZeroMemory(check);
   bool check_ok = OrderCheck(request, check);
   if(!check_ok || !CheckRetcodeAccepted(check.retcode))
   {
      reason = check_ok ? "order_check_rejected" : "order_check_failed";
      payload = "{\"check\":" + TradeCheckJson(check) + "}";
      return false;
   }

   bool sent = OrderSend(request, result);
   payload = "{\"result\":" + TradeResultJson(result) + "}";
   if(!sent)
   {
      reason = "order_send_failed";
      return false;
   }
   reason = IntegerToString((long)result.retcode);
   return TradeRetcodeAccepted(result.retcode);
}

bool HandleCancelOrder(const string json, string &reason, string &payload)
{
   ulong ticket = (ulong)JsonLongValue(json, "order", JsonLongValue(json, "ticket", JsonLongValue(json, "order_ticket", JsonLongValue(json, "pending_order_ticket", 0))));
   long expected_magic = JsonLongValue(json, "magic", 0);
   if(ticket == 0)
   {
      reason = "missing_order_ticket";
      payload = "{}";
      return false;
   }
   if(!OrderSelect(ticket))
   {
      reason = "order_not_found";
      payload = "{\"order\":" + IntegerToString((long)ticket) + "}";
      return false;
   }
   string symbol = OrderGetString(ORDER_SYMBOL);
   long order_magic = OrderGetInteger(ORDER_MAGIC);
   long order_type = OrderGetInteger(ORDER_TYPE);
   if(expected_magic > 0 && order_magic > 0 && expected_magic != order_magic)
   {
      reason = "order_magic_mismatch";
      payload = "{\"order\":" + IntegerToString((long)ticket) + ",\"magic\":" + IntegerToString(order_magic) + "}";
      return false;
   }

   MqlTradeRequest request;
   MqlTradeResult result;
   ZeroMemory(request);
   ZeroMemory(result);
   request.action = TRADE_ACTION_REMOVE;
   request.order = ticket;
   request.symbol = symbol;
   request.magic = expected_magic;
   request.comment = JsonStringValue(json, "comment", "CNTX_EABridge cancel");

   bool sent = OrderSend(request, result);
   payload = "{"
      + "\"result\":" + TradeResultJson(result) + ","
      + "\"order\":" + IntegerToString((long)ticket) + ","
      + "\"ticket\":" + IntegerToString((long)ticket) + ","
      + "\"symbol\":\"" + JsonEscape(symbol) + "\","
      + "\"order_type\":\"" + JsonEscape(OrderTypeLabel(order_type)) + "\","
      + "\"pending_order\":true,"
      + "\"execution_status\":\"" + (sent && TradeRetcodeAccepted(result.retcode) ? "CANCELLED" : "REJECTED") + "\","
      + "\"retcode\":" + IntegerToString((long)result.retcode)
      + "}";
   if(!sent)
   {
      reason = "order_cancel_failed";
      return false;
   }
   reason = IntegerToString((long)result.retcode);
   return TradeRetcodeAccepted(result.retcode);
}

bool HandleCancelPendingOrders(const string command_type, const string json, string &reason, string &payload)
{
   string scope = command_type;
   StringToUpper(scope);
   long expected_magic = JsonLongValue(json, "magic", 0);
   string requested_symbol = JsonStringValue(json, "symbol", JsonStringValue(json, "requested_symbol", ""));
   string symbol = "";
   if(StringLen(requested_symbol) > 0)
      symbol = ResolveTradeSymbol(requested_symbol);

   if(scope == "CANCEL_ALL_PENDING_BY_MAGIC" && expected_magic <= 0)
   {
      reason = "missing_magic";
      payload = "{}";
      return false;
   }
   if(scope == "CANCEL_PENDING_BY_SYMBOL_ACCOUNT")
   {
      if(StringLen(requested_symbol) <= 0)
      {
         reason = "missing_symbol";
         payload = "{}";
         return false;
      }
      if(StringLen(symbol) <= 0)
      {
         reason = IsGoldSymbol(requested_symbol) ? "broker_symbol_not_mapped" : "symbol_not_found";
         payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"chart_symbol\":\"" + JsonEscape(_Symbol) + "\",\"server\":\"" + JsonEscape(AccountInfoString(ACCOUNT_SERVER)) + "\"}";
         return false;
      }
   }
   if(scope == "CANCEL_ALL_PENDING_BY_MAGIC" && StringLen(requested_symbol) > 0 && StringLen(symbol) <= 0)
   {
      reason = IsGoldSymbol(requested_symbol) ? "broker_symbol_not_mapped" : "symbol_not_found";
      payload = "{\"requested_symbol\":\"" + JsonEscape(requested_symbol) + "\",\"chart_symbol\":\"" + JsonEscape(_Symbol) + "\",\"server\":\"" + JsonEscape(AccountInfoString(ACCOUNT_SERVER)) + "\"}";
      return false;
   }

   int matched_count = 0;
   int cancelled_count = 0;
   int failed_count = 0;
   string results = "[";
   for(int i = OrdersTotal() - 1; i >= 0; i--)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0 || !OrderSelect(ticket))
         continue;
      string order_symbol = OrderGetString(ORDER_SYMBOL);
      long order_magic = OrderGetInteger(ORDER_MAGIC);
      bool match = false;
      if(scope == "CANCEL_ALL_PENDING_BY_MAGIC")
         match = (order_magic == expected_magic && (StringLen(symbol) <= 0 || order_symbol == symbol));
      else if(scope == "CANCEL_PENDING_BY_SYMBOL_ACCOUNT")
         match = (order_symbol == symbol && (expected_magic <= 0 || order_magic == expected_magic));
      if(!match)
         continue;

      matched_count++;
      long order_type = OrderGetInteger(ORDER_TYPE);
      MqlTradeRequest request;
      MqlTradeResult result;
      ZeroMemory(request);
      ZeroMemory(result);
      request.action = TRADE_ACTION_REMOVE;
      request.order = ticket;
      request.symbol = order_symbol;
      request.magic = expected_magic;
      request.comment = JsonStringValue(json, "comment", "CNTX_EABridge cancel pending");

      bool sent = OrderSend(request, result);
      bool ok = sent && TradeRetcodeAccepted(result.retcode);
      if(ok)
         cancelled_count++;
      else
         failed_count++;
      if(results != "[")
         results += ",";
      results += "{"
         + "\"order\":" + IntegerToString((long)ticket) + ","
         + "\"ticket\":" + IntegerToString((long)ticket) + ","
         + "\"symbol\":\"" + JsonEscape(order_symbol) + "\","
         + "\"magic\":" + IntegerToString(order_magic) + ","
         + "\"order_type\":\"" + JsonEscape(OrderTypeLabel(order_type)) + "\","
         + "\"pending_order\":true,"
         + "\"accepted\":" + BoolJson(ok) + ","
         + "\"execution_status\":\"" + (ok ? "CANCELLED" : "REJECTED") + "\","
         + "\"retcode\":" + IntegerToString((long)result.retcode) + ","
         + "\"result\":" + TradeResultJson(result)
         + "}";
   }
   results += "]";

   string status = "CANCELLED";
   if(matched_count <= 0)
      status = "NO_MATCHING_PENDING_ORDERS";
   else if(failed_count > 0)
      status = "PARTIAL_FAILED";
   payload = "{"
      + "\"command_type\":\"" + JsonEscape(scope) + "\","
      + "\"pending_order\":true,"
      + "\"execution_status\":\"" + status + "\","
      + "\"matched_count\":" + IntegerToString(matched_count) + ","
      + "\"cancelled_count\":" + IntegerToString(cancelled_count) + ","
      + "\"failed_count\":" + IntegerToString(failed_count) + ","
      + "\"symbol\":\"" + JsonEscape(symbol) + "\","
      + "\"magic\":" + IntegerToString(expected_magic) + ","
      + "\"results\":" + results
      + "}";
   if(matched_count <= 0)
   {
      reason = "no_matching_pending_orders";
      return true;
   }
   if(failed_count > 0)
   {
      reason = "pending_cancel_partial_failed";
      return false;
   }
   reason = "ok";
   return true;
}

bool WriteHeartbeat()
{
   string payload = "{"
      + "\"bridge_id\":\"" + JsonEscape(g_bridge_id) + "\","
      + "\"status\":\"alive\","
      + "\"updated_at\":" + IntegerToString((long)TimeLocal()) + ","
      + "\"positions\":" + PositionsSnapshotJson() + ","
      + "\"orders\":" + OrdersSnapshotJson() + ","
      + "\"account\":" + AccountSnapshotJson()
      + "}";
   bool local_ok = WriteTextFile(PathJoin(g_root, "heartbeat.json"), payload);
   if(!local_ok)
      Print("CNTX EA Bridge heartbeat write failed bridge_id=", g_bridge_id);
   return local_ok;
}

void WriteBridgeMarker(const string name, const string stage)
{
   string payload = "{"
      + "\"bridge_id\":\"" + JsonEscape(g_bridge_id) + "\","
      + "\"stage\":\"" + JsonEscape(stage) + "\","
      + "\"updated_at\":" + IntegerToString((long)TimeLocal())
      + "}";
   bool local_ok = WriteTextFile(PathJoin(g_root, name), payload);
   if(!local_ok)
      Print("CNTX EA Bridge marker write failed bridge_id=", g_bridge_id, " marker=", name);
}

void HandleRequestFile(const string req_name)
{
   string req_path = PathJoin(g_requests, req_name);
   string json = ReadTextFile(req_path);
   if(StringLen(json) <= 0)
      return;

   string request_id = JsonStringValue(json, "request_id", "");
   string command_type = JsonStringValue(json, "command_type", "");
   StringToUpper(command_type);
   if(StringLen(request_id) <= 0)
      request_id = StringSubstr(req_name, 0, StringLen(req_name) - 5);
   if(SeenRequestId(request_id))
   {
      string duplicate_resp = ResponseJson(request_id, command_type, false, "duplicate_request", "{}");
      WriteTextFile(PathJoin(g_responses, request_id + ".json"), duplicate_resp);
      FileDelete(req_path);
      return;
   }

   string payload = "{}";
   bool accepted = true;
   string reason = "ok";

   if(command_type == "PING")
   {
      payload = "{\"pong\":true,\"positions\":" + PositionsSnapshotJson() + ",\"orders\":" + OrdersSnapshotJson() + ",\"account\":" + AccountSnapshotJson() + "}";
   }
    else if(command_type == "SYNC_STATE" || command_type == "HEALTH")
    {
       payload = "{\"positions\":" + PositionsSnapshotJson() + ",\"orders\":" + OrdersSnapshotJson() + ",\"account\":" + AccountSnapshotJson() + "}";
    }
    else if(command_type == "PLACE_ORDER")
    {
       accepted = HandlePlaceOrder(json, reason, payload);
    }
     else if(command_type == "CLOSE_ORDER")
     {
        accepted = HandleCloseOrder(json, reason, payload);
     }
     else if(command_type == "CANCEL_ORDER" || command_type == "DELETE_ORDER")
     {
        accepted = HandleCancelOrder(json, reason, payload);
     }
     else if(command_type == "CANCEL_ALL_PENDING_BY_MAGIC" || command_type == "CANCEL_PENDING_BY_SYMBOL_ACCOUNT")
     {
        accepted = HandleCancelPendingOrders(command_type, json, reason, payload);
     }
     else if(command_type == "GET_RATES")
    {
       accepted = HandleGetRates(json, reason, payload);
    }
    else if(command_type == "GET_TICK")
    {
       accepted = HandleGetTick(json, reason, payload);
    }
    else if(command_type == "SYMBOL_INFO")
    {
       accepted = HandleSymbolInfo(json, reason, payload);
    }
   else
   {
      accepted = false;
      reason = "unsupported_command";
      payload = "{}";
   }

   string resp = ResponseJson(request_id, command_type, accepted, reason, payload);
   WriteTextFile(PathJoin(g_responses, request_id + ".json"), resp);
   RememberRequestId(request_id);
   FileDelete(req_path);
}

void ProcessRequests()
{
   string pattern = PathJoin(g_requests, "*.json");
   string name = "";
   long search = FileFindFirst(pattern, name);
   if(search == INVALID_HANDLE)
      return;
   do
   {
      if(name != "." && name != "..")
         HandleRequestFile(name);
   }
   while(FileFindNext(search, name));
   FileFindClose(search);
}

bool BridgeInit()
{
   g_bridge_id = CleanBridgeId(InpBridgeId);
   if(StringLen(g_bridge_id) <= 0)
   {
      Print("CNTX EA Bridge invalid bridge_id");
      return false;
   }
   EnsureBridgeFolders();
   Print("CNTX EA Bridge Lab init begin bridge_id=", g_bridge_id, " root=", g_root);
   WriteBridgeMarker("init_seen.json", "oninit_begin");
   if(WriteHeartbeat())
      g_last_heartbeat_ms = (ulong)GetTickCount();
   WriteBridgeMarker("init_ready.json", "oninit_ready");
   Print("CNTX EA Bridge Lab started bridge_id=", g_bridge_id, " root=", g_root);
   return true;
}

int OnInit()
{
   g_bridge_id = CleanBridgeId(InpBridgeId);
   EnsureBridgeFolders();
   Print("CNTX_EABridge_Lab OnInit ENTER bridge_id=", g_bridge_id,
         " bridge_dir=", g_root,
         " data_path=", TerminalInfoString(TERMINAL_DATA_PATH),
         " common_path=", TerminalInfoString(TERMINAL_COMMONDATA_PATH));
   WriteBridgeMarker("init_seen.json", "oninit_enter");
   if(StringLen(g_bridge_id) <= 0)
   {
      Print("CNTX EA Bridge invalid bridge_id");
      return INIT_FAILED;
   }
   if(WriteHeartbeat())
      g_last_heartbeat_ms = (ulong)GetTickCount();
   WriteBridgeMarker("init_ready.json", "oninit_ready");
   ResetLastError();
   if(!EventSetMillisecondTimer(MathMax(100, InpPollMs)))
   {
      Print("CNTX EA Bridge timer setup failed bridge_id=", g_bridge_id, " err=", GetLastError());
      return INIT_FAILED;
   }
   Print("CNTX EA Bridge Lab started bridge_id=", g_bridge_id, " root=", g_root);
   return INIT_SUCCEEDED;
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("CNTX EA Bridge Lab stopped bridge_id=", g_bridge_id, " reason=", reason);
}

void OnTimer()
{
   ProcessRequests();
   ulong now_ms = (ulong)GetTickCount();
   ulong interval = (ulong)MathMax(1, InpHeartbeatSec) * 1000;
   if(g_last_heartbeat_ms == 0 || now_ms - g_last_heartbeat_ms >= interval)
   {
      WriteHeartbeat();
      g_last_heartbeat_ms = now_ms;
   }
}
