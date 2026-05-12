#property strict

input string InpMarkerPrefix = "canary_ea";

string MarkerFile(const string suffix)
{
   return InpMarkerPrefix + "_" + suffix + ".json";
}

void WriteMarker(const string suffix)
{
   string name = MarkerFile(suffix);
   ResetLastError();
   int handle = FileOpen(name, FILE_WRITE | FILE_TXT | FILE_COMMON | FILE_ANSI);
   if(handle == INVALID_HANDLE)
   {
      Print("CANARY_EA FileOpen failed file=", name, " error=", GetLastError());
      return;
   }
   FileWriteString(handle, "{\"marker\":\"" + suffix + "\",\"time\":\"" + TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS) + "\"}");
   FileFlush(handle);
   FileClose(handle);
}

int OnInit()
{
   Print("CANARY_EA OnInit ENTER");
   WriteMarker("init_seen");
   ResetLastError();
   if(!EventSetTimer(1))
   {
      Print("CANARY_EA EventSetTimer failed error=", GetLastError());
      return INIT_FAILED;
   }
   return INIT_SUCCEEDED;
}

void OnTimer()
{
   WriteMarker("heartbeat");
}

void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("CANARY_EA OnDeinit reason=", reason);
}
