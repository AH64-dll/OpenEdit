/* Orca Editor 1.4.0+orca.3 -- small native x64 GUI entry point.
 * Source license: MIT. No user-supplied arguments, network calls or elevation.
 * Absolute Windows PowerShell path; RemoteSigned for this process; keep machine policy and MOTW intact.
 * The template contains only a trusted path and literal arguments, not shell commands.
 */
#define WIN32_LEAN_AND_MEAN
#define UNICODE
#include <windows.h>
#include <wchar.h>
#include <stdlib.h>
static int fail(const wchar_t *msg) {
    MessageBoxW(NULL,msg,L"Orca Editor",MB_OK|MB_ICONINFORMATION);
    return 1;
}
int WINAPI wWinMain(HINSTANCE h,HINSTANCE prev,LPWSTR args,int show) {
    (void)h;(void)prev;(void)args;(void)show;
    wchar_t script[32768], system[32768], cmd[32768];
    DWORD n = GetEnvironmentVariableW(L"LOCALAPPDATA",script,32768);
    const wchar_t suffix[]=L"\\OrcaEditor\\1.4.0-orca.3\\Start-Orca.ps1";
    if(!n|| n>=32768 || n + (sizeof(suffix)/sizeof(wchar_t))>32768)
        return fail(L"Orca could not locate your local application directory.");
    wcscat(script,suffix);
    if(GetFileAttributesW(script)==INVALID_FILE_ATTRIBUTES)
        return fail(L"Install this build first: extract the whole ZIP, then open Install-Orca.cmd.");
    const wchar_t ps[]=L"\\WindowsPowerShell\\v1.0\\powershell.exe";
    UINT u=GetSystemDirectoryW(system,32768);
    if(!u||u>=32768||u+sizeof(ps)/sizeof(wchar_t)>32768)
        return fail(L"Windows PowerShell was not found.");
    wcscat(system,ps);
    if(wcslen(system)+wcslen(script)+130>=32768)
        return fail(L"Your installation path exceeds the Windows command-line length limit.");
    swprintf(cmd,32768,L"\"%ls\" -NoLogo -NoProfile -ExecutionPolicy RemoteSigned -File \"%ls\"",system,script);
    STARTUPINFOW si={0}; PROCESS_INFORMATION pi={0}; si.cb=sizeof(si);
    if(!CreateProcessW(system,cmd,NULL,NULL,FALSE,CREATE_NEW_CONSOLE,NULL,NULL,&si,&pi))
        return fail(L"Windows could not start Orca. Use the documented Start-Orca.cmd and check the reported error.");
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess); return 0;
}
