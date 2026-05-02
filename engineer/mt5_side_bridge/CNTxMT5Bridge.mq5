//+------------------------------------------------------------------+
//| CNTx MT5 Side Bridge                                             |
//| MVP read-only bridge for Windows runner slots.                   |
//| No live order execution is enabled in this version.              |
//+------------------------------------------------------------------+
#property strict
#property version   "1.000"
#property description "CNTx MT5-side file queue bridge MVP"

string BridgeRoot = "CNTxBridge";
int TimerSeconds = 1;

string RequestsDir() { return BridgeRoot + "\\requests"; }
string ProcessingDir() { return BridgeRoot + "\\processing"; }
string ResponsesDir() { return BridgeRoot + "\\responses"; }
string DeadletterDir() { return BridgeRoot + "\\deadletter"; }

int OnInit()
{
   // Keep startup extremely light. MT5 may cancel EA initialization if the
   // first-run terminal layer is busy; folders are created by the installer.
   EventSetTimer(MathMax(1, TimerSeconds));
   Print("CNTxMT5Bridge initialized; waiting for timer heartbeat");
   return(INIT_SUCCEEDED);
}

void OnDeinit(const int reason)
{
   EventKillTimer();
}

void OnTimer()
{
   WriteHeartbeat();
   ProcessRequests();
}

string JsonEscape(string value)
{
   StringReplace(value, "\\", "\\\\");
   StringReplace(value, "\"", "\\\"");
   StringReplace(value, "\r", "\\r");
   StringReplace(value, "\n", "\\n");
   return value;
}

string ReadTextFile(string path)
{
   int handle = FileOpen(path, FILE_READ | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
      return "";
   string text = "";
   while(!FileIsEnding(handle))
      text += FileReadString(handle);
   FileClose(handle);
   return text;
}

bool WriteTextFile(string path, string text)
{
   int handle = FileOpen(path, FILE_WRITE | FILE_TXT | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("CNTxMT5Bridge FileOpen write failed: ", path, " err=", GetLastError());
      return false;
   }
   FileWriteString(handle, text);
   FileClose(handle);
   return true;
}

string ExtractJsonString(string text, string key)
{
   string marker = "\"" + key + "\"";
   int pos = StringFind(text, marker);
   if(pos < 0)
      return "";
   int colon = StringFind(text, ":", pos + StringLen(marker));
   if(colon < 0)
      return "";
   int first = StringFind(text, "\"", colon + 1);
   if(first < 0)
      return "";
   int second = StringFind(text, "\"", first + 1);
   if(second < 0)
      return "";
   return StringSubstr(text, first + 1, second - first - 1);
}

bool ExtractJsonBool(string text, string key)
{
   string marker = "\"" + key + "\"";
   int pos = StringFind(text, marker);
   if(pos < 0)
      return false;
   int colon = StringFind(text, ":", pos + StringLen(marker));
   if(colon < 0)
      return false;
   string tail = StringSubstr(text, colon + 1, 8);
   StringToLower(tail);
   return StringFind(tail, "true") >= 0;
}

string NowJsonPrefix()
{
   return "\"processed_at\":" + IntegerToString((int)TimeCurrent());
}

void WriteHeartbeat()
{
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   string payload = "{";
   payload += "\"schema_version\":1,";
   payload += "\"bridge\":\"CNTxMT5Bridge\",";
   payload += "\"created_at\":" + IntegerToString((int)TimeLocal()) + ",";
   payload += "\"account_login\":\"" + IntegerToString((int)login) + "\",";
   payload += "\"server\":\"" + JsonEscape(server) + "\"";
   payload += "}";
   WriteTextFile(BridgeRoot + "\\heartbeat.json", payload);
}

string AccountPayload()
{
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   string company = AccountInfoString(ACCOUNT_COMPANY);
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   string payload = "{";
   payload += "\"login\":\"" + IntegerToString((int)login) + "\",";
   payload += "\"account_login\":\"" + IntegerToString((int)login) + "\",";
   payload += "\"server\":\"" + JsonEscape(server) + "\",";
   payload += "\"company\":\"" + JsonEscape(company) + "\",";
   payload += "\"balance\":" + DoubleToString(balance, 2) + ",";
   payload += "\"equity\":" + DoubleToString(equity, 2);
   payload += "}";
   return payload;
}

string PositionsPayload()
{
   string payload = "{\"positions\":[";
   int total = PositionsTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0)
         continue;
      if(i > 0)
         payload += ",";
      payload += "{";
      payload += "\"ticket\":\"" + IntegerToString((int)ticket) + "\",";
      payload += "\"symbol\":\"" + JsonEscape(PositionGetString(POSITION_SYMBOL)) + "\",";
      payload += "\"volume\":" + DoubleToString(PositionGetDouble(POSITION_VOLUME), 2) + ",";
      payload += "\"type\":" + IntegerToString((int)PositionGetInteger(POSITION_TYPE));
      payload += "}";
   }
   payload += "]}";
   return payload;
}

string OrdersPayload()
{
   string payload = "{\"orders\":[";
   int total = OrdersTotal();
   for(int i = 0; i < total; i++)
   {
      ulong ticket = OrderGetTicket(i);
      if(ticket == 0)
         continue;
      if(i > 0)
         payload += ",";
      payload += "{";
      payload += "\"ticket\":\"" + IntegerToString((int)ticket) + "\",";
      payload += "\"symbol\":\"" + JsonEscape(OrderGetString(ORDER_SYMBOL)) + "\",";
      payload += "\"volume_current\":" + DoubleToString(OrderGetDouble(ORDER_VOLUME_CURRENT), 2) + ",";
      payload += "\"type\":" + IntegerToString((int)OrderGetInteger(ORDER_TYPE));
      payload += "}";
   }
   payload += "]}";
   return payload;
}

string BuildResponse(string request, bool accepted, string reason, string payload)
{
   string commandId = ExtractJsonString(request, "command_id");
   string idem = ExtractJsonString(request, "idempotency_key");
   string slotId = ExtractJsonString(request, "slot_id");
   long login = AccountInfoInteger(ACCOUNT_LOGIN);
   string server = AccountInfoString(ACCOUNT_SERVER);
   string response = "{";
   response += "\"schema_version\":1,";
   response += "\"slot_id\":\"" + JsonEscape(slotId) + "\",";
   response += "\"command_id\":\"" + JsonEscape(commandId) + "\",";
   response += "\"idempotency_key\":\"" + JsonEscape(idem) + "\",";
   response += "\"accepted\":" + (accepted ? "true" : "false") + ",";
   response += "\"reason\":\"" + JsonEscape(reason) + "\",";
   response += "\"account_login\":\"" + IntegerToString((int)login) + "\",";
   response += "\"server\":\"" + JsonEscape(server) + "\",";
   response += NowJsonPrefix() + ",";
   response += "\"payload\":" + payload + ",";
   response += "\"error_code\":\"\"";
   response += "}";
   return response;
}

string HandleRequest(string request)
{
   string command = ExtractJsonString(request, "command_type");
   string expectedLogin = ExtractJsonString(request, "account_login_expected");
   string expectedServer = ExtractJsonString(request, "server_expected");
   bool dryRun = ExtractJsonBool(request, "dry_run");
   long actualLogin = AccountInfoInteger(ACCOUNT_LOGIN);
   string actualServer = AccountInfoString(ACCOUNT_SERVER);

   if(expectedLogin != "" && expectedLogin != IntegerToString((int)actualLogin))
      return BuildResponse(request, false, "wrong_account", "{}");
   if(expectedServer != "" && expectedServer != actualServer)
      return BuildResponse(request, false, "server_mismatch", "{}");

   if(command == "HEARTBEAT" || command == "GET_ACCOUNT")
      return BuildResponse(request, true, "ok", AccountPayload());
   if(command == "GET_POSITIONS")
      return BuildResponse(request, true, "ok", PositionsPayload());
   if(command == "GET_ORDERS")
      return BuildResponse(request, true, "ok", OrdersPayload());
   if(command == "VALIDATE_ORDER")
      return BuildResponse(request, true, dryRun ? "dry_run_validated" : "validated", "{\"dry_run\":" + (dryRun ? "true" : "false") + "}");
   if(command == "PLACE_ORDER" || command == "MODIFY_ORDER" || command == "CLOSE_ORDER")
      return BuildResponse(request, false, "live_order_disabled_in_bridge_mvp", "{}");
   return BuildResponse(request, false, "unsupported_command", "{}");
}

void ProcessRequests()
{
   string fileName = "";
   long search = FileFindFirst(RequestsDir() + "\\*.json", fileName);
   if(search == INVALID_HANDLE)
      return;
   do
   {
      string requestPath = RequestsDir() + "\\" + fileName;
      string request = ReadTextFile(requestPath);
      if(request == "")
      {
         FileDelete(requestPath);
         continue;
      }
      string commandId = ExtractJsonString(request, "command_id");
      if(commandId == "")
         commandId = StringSubstr(fileName, 0, StringLen(fileName) - 5);
      string response = HandleRequest(request);
      WriteTextFile(ResponsesDir() + "\\" + commandId + ".json", response);
      FileDelete(requestPath);
   }
   while(FileFindNext(search, fileName));
   FileFindClose(search);
}
