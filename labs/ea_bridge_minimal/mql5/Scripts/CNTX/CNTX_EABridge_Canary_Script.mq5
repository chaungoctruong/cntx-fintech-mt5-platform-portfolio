#property strict

input int InpRunSeconds = 180;
input string InpMarkerPrefix = "canary_script";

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
      Print("CANARY_SCRIPT FileOpen failed file=", name, " error=", GetLastError());
      return;
   }
   FileWriteString(handle, "{\"marker\":\"" + suffix + "\",\"time\":\"" + TimeToString(TimeCurrent(), TIME_DATE | TIME_SECONDS) + "\"}");
   FileFlush(handle);
   FileClose(handle);
}

void OnStart()
{
   Print("CANARY_SCRIPT OnStart ENTER");
   WriteMarker("start_seen");
   datetime deadline = TimeCurrent() + InpRunSeconds;
   while(!IsStopped() && TimeCurrent() <= deadline)
   {
      WriteMarker("heartbeat");
      Sleep(1000);
   }
}
