#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <d3d9.h>
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cwchar>
#include <string>
#include <unordered_map>
#include <vector>
#include "MinHook.h"
#include "forward_metadata.hpp"

struct Frame {
    unsigned edi, esi, ebp, esp, ebx, edx, ecx, eax, flags, caller;
    unsigned args[1];
};
struct Half {
    unsigned value, caller;
    int x, y;
    unsigned palette, color, size;
};
struct Character { unsigned index; bool ready; };
struct Scale { float x, y; };
struct NameTemplate {
    std::string prefix, suffix, replacement;
    size_t nameOffset;
};
static Half half{};
static Character character{};
static void *glyphOriginal, *spriteOriginal, *paragraphOriginal, *labelOriginal, *messageOriginal, *tooltipOriginal, *paragraphSpriteOriginal;
static void *wordBoundaryOriginal, *wordBoundaryNext;
static void *compareOriginal;
static uintptr_t imageBase;
static uint32_t glyphCount;
static std::unordered_map<uint32_t, std::pair<std::string, std::string>> nativeLabels;
static std::unordered_map<std::string, std::string> displayText;
static std::unordered_map<std::string, std::string> helpCaptions;
static std::unordered_map<std::string, std::string> helpKeys;
static std::unordered_map<std::string, std::string> localizedParagraphs;
static std::vector<NameTemplate> nameTemplates;
static std::unordered_map<std::string, std::string> localizedBiographies;
static IDirect3DDevice9* atlasDevice;
static IDirect3DTexture9* atlas;
static INIT_ONCE setup = INIT_ONCE_STATIC_INIT;
static INIT_ONCE systemSetup = INIT_ONCE_STATIC_INIT;
FARPROC g_forwards[AVZH_FORWARD_COUNT]{};

static bool localPath(wchar_t (&path)[MAX_PATH], const wchar_t* name) {
    DWORD length = GetModuleFileNameW(nullptr, path, MAX_PATH);
    if (!length || length >= MAX_PATH) return false;
    wchar_t* slash = wcsrchr(path, L'\\');
    if (!slash) return false;
    *slash = L'\0';
    return wcscat_s(path, name) == 0;
}

static void logLine(const char* output) {
    wchar_t path[MAX_PATH]{};
    if (!localPath(path, L"\\KOTCChinese\\runtime.log")) return;
    HANDLE log = CreateFileW(path, FILE_APPEND_DATA,
                             FILE_SHARE_READ, nullptr, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (log != INVALID_HANDLE_VALUE) {
        DWORD count;
        WriteFile(log, output, static_cast<DWORD>(strlen(output)), &count, nullptr);
        CloseHandle(log);
    }
}

static bool loadAtlas(IDirect3DDevice9* device) {
    if (atlas && atlasDevice == device) return true;
    if (atlas) { atlas->Release(); atlas = nullptr; }
    atlasDevice = device;
    HMODULE d3dx = GetModuleHandleW(L"d3dx9_35.dll");
    using LoadTexture = HRESULT (WINAPI*)(IDirect3DDevice9*, LPCWSTR, IDirect3DTexture9**);
    auto load = reinterpret_cast<LoadTexture>(GetProcAddress(d3dx, "D3DXCreateTextureFromFileW"));
    wchar_t path[MAX_PATH]{};
    return load && localPath(path, L"\\KOTCChinese\\glyphs.png") &&
        SUCCEEDED(load(device, path, &atlas));
}

static bool readExact(HANDLE file, void* buffer, DWORD size) {
    DWORD read = 0;
    return ReadFile(file, buffer, size, &read, nullptr) && read == size;
}

static bool loadLookup(HANDLE file) {
    char signature[4];
    uint32_t header[2];
    if (!readExact(file, signature, sizeof(signature)) || memcmp(signature, "KTL1", 4) ||
        !readExact(file, header, sizeof(header)) || header[0] > 4032 || header[1] > 20000) return false;
    glyphCount = header[0];
    for (uint32_t i = 0; i < header[1]; ++i) {
        uint32_t fields[3];
        if (!readExact(file, fields, sizeof(fields)) || !fields[1] || !fields[2] ||
            fields[1] > 10000 || fields[2] > 20000) return false;
        std::string source(fields[1], '\0'), target(fields[2], '\0');
        if (!readExact(file, source.data(), fields[1]) || !readExact(file, target.data(), fields[2]) ||
            source.find('\0') != std::string::npos || target.find('\0') != std::string::npos) return false;
        if (fields[0] == UINT32_MAX) {
            if (source.front() != '@' || source.back() != '@' || target.front() != '@' || target.back() != '@' ||
                !helpCaptions.emplace(source, target).second) return false;
            helpKeys.emplace(target, source);
            continue;
        }
        if (fields[0] == UINT32_MAX - 1) {
            const size_t sourceName = source.find("%s"), targetName = target.find("%s");
            if (sourceName == std::string::npos || targetName == std::string::npos ||
                source.find("%s", sourceName + 2) != std::string::npos ||
                target.find("%s", targetName + 2) != std::string::npos) return false;
            nameTemplates.push_back({source.substr(0, sourceName), source.substr(sourceName + 2),
                                     std::move(target), targetName});
            continue;
        }
        if (fields[0] && !nativeLabels.emplace(fields[0], std::make_pair(source, target)).second) return false;
        auto pair = displayText.emplace(source, target);
        if (!pair.second && pair.first->second != target) pair.first->second.clear();
    }
    unsigned char extra;
    DWORD read = 0;
    return ReadFile(file, &extra, 1, &read, nullptr) && read == 0;
}

static const char* translated(const char* source, size_t maxLength) {
    if (!source || !*source) return source;
    const uintptr_t address = reinterpret_cast<uintptr_t>(source);
    if (address >= imageBase && address - imageBase <= UINT32_MAX) {
        const auto named = nativeLabels.find(static_cast<uint32_t>(address - imageBase));
        if (named != nativeLabels.end() && named->second.second.size() <= maxLength && named->second.first == source)
            return named->second.second.c_str();
    }
    const auto found = displayText.find(source);
    if (found == displayText.end() || found->second.empty() || found->second.size() > maxLength) return source;
    return found->second.c_str();
}

static bool isLead(unsigned byte) { return byte >= 0x80 && byte < 0xc0 && byte != 0xa3; }
static bool isTrail(unsigned byte) { return byte >= 0xc0 && byte <= 0xff; }

static const char* localizeBiography(const char* source) {
    if (!source || !*source || nameTemplates.empty()) return source;
    const auto known = localizedBiographies.find(source);
    if (known != localizedBiographies.end()) return known->second.c_str();
    if (localizedBiographies.size() >= 1024) return source;
    const size_t length = strlen(source);
    for (const auto& pattern : nameTemplates) {
        const size_t fixedLength = pattern.prefix.size() + pattern.suffix.size();
        if (length <= fixedLength || length - fixedLength > 31 ||
            memcmp(source, pattern.prefix.data(), pattern.prefix.size()) ||
            memcmp(source + length - pattern.suffix.size(), pattern.suffix.data(), pattern.suffix.size())) continue;
        std::string result = pattern.replacement;
        result.replace(pattern.nameOffset, 2, source + pattern.prefix.size(), length - fixedLength);
        return localizedBiographies.emplace(source, std::move(result)).first->second.c_str();
    }
    return source;
}

static const char* localizeLinks(const char* source) {
    if (!source || helpCaptions.empty() || !strchr(source, '@')) return source;
    const auto known = localizedParagraphs.find(source);
    if (known != localizedParagraphs.end()) return known->second.c_str();
    if (localizedParagraphs.size() >= 16384) return source;
    std::string output;
    bool changed = false;
    const char* cursor = source;
    while (*cursor) {
        const char* start = strchr(cursor, '@');
        if (!start) break;
        const char* end = strchr(start + 1, '@');
        if (!end || end - start > 100) break;
        output.append(cursor, start);
        std::string key(start, end + 1);
        for (char& byte : key) if (byte >= 'a' && byte <= 'z') byte += 'A' - 'a';
        const auto alias = helpCaptions.find(key);
        if (alias == helpCaptions.end()) {
            output.append(start, end + 1);
        } else {
            if (!output.empty() && strchr(" \r\n", output.back()) == nullptr &&
                !isTrail(static_cast<unsigned char>(output.back()))) output += ' ';
            output += alias->second;
            if (end[1] != '\0' && strchr(" \r\n", end[1]) == nullptr) output += ' ';
            changed = true;
        }
        cursor = end + 1;
    }
    if (!changed) return source;
    output += cursor;
    return localizedParagraphs.emplace(source, std::move(output)).first->second.c_str();
}

extern "C" void __cdecl translateParagraph(Frame* frame) {
    const auto source = localizeBiography(translated(reinterpret_cast<const char*>(frame->args[0]), 10000));
    frame->args[0] = reinterpret_cast<unsigned>(frame->args[7] == 1 ? localizeLinks(source) : source);
}

extern "C" void __cdecl translateLabel(Frame* frame) {
    frame->args[0] = reinterpret_cast<unsigned>(translated(reinterpret_cast<const char*>(frame->args[0]), 190));
}

extern "C" void __cdecl translateMessage(Frame* frame) {
    const unsigned width = (frame->args[4] & 0xff) == 1 ? 39 : 63;
    const unsigned column = frame->args[2];
    if (column < width) {
        const unsigned limit = (std::min)(width - column, frame->edx);
        frame->args[0] = reinterpret_cast<unsigned>(translated(reinterpret_cast<const char*>(frame->args[0]), limit));
    }
}

extern "C" void __cdecl translateTooltip(Frame* frame) {
    frame->edx = reinterpret_cast<unsigned>(translated(reinterpret_cast<const char*>(frame->edx), 190));
}

extern "C" void __cdecl restoreHelpKey(Frame* frame) {
    if (frame->caller - imageBase != 0xa850) return;
    const auto source = reinterpret_cast<const char*>(frame->args[0]);
    const auto key = helpKeys.find(source);
    if (key != helpKeys.end()) frame->args[0] = reinterpret_cast<unsigned>(key->second.c_str());
}

static bool pairGlyph(Half current, unsigned scale, int& x) {
    const bool pair = isLead(current.value) != isLead(half.value);
    if (half.value && pair && current.caller == half.caller &&
        current.y == half.y && current.palette == half.palette && current.color == half.color &&
        current.size == half.size) {
        const Half& left = isLead(current.value) ? current : half;
        const Half& right = isLead(current.value) ? half : current;
        const int advance = right.x - left.x;
        const unsigned row = left.value - 0x80 - (left.value > 0xa3 ? 1 : 0);
        const unsigned index = row * 64 + right.value - 0xc0;
        const bool adjacent = scale == 3 ? advance == 2 || advance == 3
                                          : advance == 5 || advance == 7 || advance == 8 || advance == 12;
        if (index < glyphCount && adjacent) {
            character = {index, true};
            x = left.x;
            half.value = 0;
            return true;
        }
    }
    half = current;
    return false;
}

extern "C" int __cdecl prepareGlyph(Frame* frame) {
    const unsigned code = frame->args[0] & 0xff;
    character.ready = false;
    if (!isLead(code) && !isTrail(code)) {
        half.value = 0;
        return 0;
    }
    const Half current{code, frame->caller, static_cast<int>(frame->args[1]),
                       static_cast<int>(frame->args[2]), frame->args[3], frame->edx, frame->args[6]};
    int x;
    if (!pairGlyph(current, 1, x)) return 1;
    frame->args[0] = 'M';
    frame->args[1] = x;
    return 0;
}

extern "C" int __cdecl prepareParagraphGlyph(Frame* frame) {
    // These six sites render linked or emphasized paragraphs straight to the
    // sprite function, bypassing the ordinary single-glyph entry point.
    int offset;
    unsigned scale = 1;
    switch (frame->caller - imageBase) {
        case 0xaa7e: case 0xac59: offset = 11; scale = 3; break;
        case 0xaabb: case 0xac91: offset = 11; break;
        case 0xab14: case 0xad36: offset = -33; break;
        default: return 0;
    }
    const unsigned code = frame->args[0] - offset;
    character.ready = false;
    if (!isLead(code) && !isTrail(code)) {
        half.value = 0;
        return 0;
    }
    const Half current{code, frame->caller, static_cast<int>(frame->args[1]),
                       static_cast<int>(frame->args[2]), 0, frame->args[3], frame->args[4]};
    int x;
    if (!pairGlyph(current, scale, x)) return 1;
    frame->args[0] = 'M' + offset;
    frame->args[1] = x;
    return 0;
}

extern "C" int __cdecl drawGlyph(Frame* frame) {
    if (!character.ready) return 0;
    character.ready = false;
    auto textureInfo = reinterpret_cast<void**>(frame->edi);
    if (!textureInfo || !textureInfo[0] || !textureInfo[1] || (frame->args[10] & 0xff) != 1)
        return 0;
    auto renderer = reinterpret_cast<void**>(textureInfo[0]);
    auto sprite = renderer[3];
    if (!sprite) return 0;
    auto vtable = *reinterpret_cast<void***>(sprite);
    using GetDevice = HRESULT (WINAPI*)(void*, IDirect3DDevice9**);
    using Matrix = HRESULT (WINAPI*)(void*, D3DMATRIX*);
    using Draw = HRESULT (WINAPI*)(void*, IDirect3DTexture9*, const RECT*, const void*, const void*, D3DCOLOR);
    IDirect3DDevice9* device = nullptr;
    if (FAILED(reinterpret_cast<GetDevice>(vtable[3])(sprite, &device)) || !device) return 0;
    bool loaded = loadAtlas(device);
    device->Release();
    if (!loaded) return 0;
    auto get = reinterpret_cast<Matrix>(vtable[4]);
    auto set = reinterpret_cast<Matrix>(vtable[5]);
    auto draw = reinterpret_cast<Draw>(vtable[9]);
    D3DMATRIX previous{};
    if (FAILED(get(sprite, &previous))) return 0;
    constexpr int cell = 32;
    Scale scale;
    memcpy(&scale, &frame->args[5], sizeof(scale));
    if (!std::isfinite(scale.x) || !std::isfinite(scale.y) || scale.x <= 0 || scale.y <= 0) return 0;
    const int nativeHeight = static_cast<int>(frame->args[4]);
    if (nativeHeight < 5 || nativeHeight > 48) return 0;
    D3DMATRIX transform{};
    transform._11 = scale.x * static_cast<float>(nativeHeight) / cell;
    transform._22 = scale.y * static_cast<float>(nativeHeight) / cell;
    transform._33 = 1.0f;
    transform._41 = static_cast<int>(frame->args[0]) * scale.x;
    transform._42 = static_cast<int>(frame->args[1]) * scale.y;
    transform._44 = 1.0f;
    const LONG left = (character.index % 64) * cell;
    const LONG top = (character.index / 64) * cell;
    RECT source{left, top, left + cell, top + cell};
    if (FAILED(set(sprite, &transform))) return 0;
    HRESULT status = draw(sprite, atlas, &source, nullptr, nullptr, frame->args[7]);
    set(sprite, &previous);
    if (SUCCEEDED(status)) {
        static bool drewGlyph;
        if (!drewGlyph) { drewGlyph = true; logLine("Drew translated text.\r\n"); }
    }
    return SUCCEEDED(status);
}

extern "C" __declspec(naked) void glyphHook() {
    __asm {
        pushfd
        pushad
        push esp
        call prepareGlyph
        add esp, 4
        test eax, eax
        jnz handled
        popad
        popfd
        jmp dword ptr [glyphOriginal]
    handled:
        popad
        popfd
        mov eax, 1
        ret
    }
}

extern "C" __declspec(naked) void spriteHook() {
    __asm {
        pushfd
        pushad
        push esp
        call drawGlyph
        add esp, 4
        test eax, eax
        jnz handled
        popad
        popfd
        jmp dword ptr [spriteOriginal]
    handled:
        popad
        popfd
        mov eax, 1
        ret 0x2c
    }
}

extern "C" __declspec(naked) void paragraphSpriteHook() {
    __asm {
        pushfd
        pushad
        push esp
        call prepareParagraphGlyph
        add esp, 4
        test eax, eax
        jnz handled
        popad
        popfd
        jmp dword ptr [paragraphSpriteOriginal]
    handled:
        popad
        popfd
        mov eax, 1
        ret 0x3c
    }
}

#define STRING_HOOK(name, helper, original) \
    extern "C" __declspec(naked) void name() { \
        __asm pushfd \
        __asm pushad \
        __asm push esp \
        __asm call helper \
        __asm add esp, 4 \
        __asm popad \
        __asm popfd \
        __asm jmp dword ptr [original] \
    }

STRING_HOOK(paragraphHook, translateParagraph, paragraphOriginal)
STRING_HOOK(labelHook, translateLabel, labelOriginal)
STRING_HOOK(messageHook, translateMessage, messageOriginal)
STRING_HOOK(tooltipHook, translateTooltip, tooltipOriginal)
STRING_HOOK(aliasCompareHook, restoreHelpKey, compareOriginal)

extern "C" int __cdecl shouldBreakWord(Frame* frame) {
    // The native word buffer is on the original paragraph routine's stack.
    const auto word = reinterpret_cast<const unsigned char*>(&frame->caller) + 0x118;
    return !(frame->ecx > 2 && word[0] == '@' &&
             !memchr(word + 1, '@', frame->ecx - 1));
}

extern "C" __declspec(naked) void wordBoundaryHook() {
    // AL has just been appended to the native word buffer. Flush on the
    // second byte of a Chinese glyph without showing an extra space.
    __asm {
        pushfd
        cmp al, 0xc0
        jb native_boundary
        pushad
        push esp
        call shouldBreakWord
        add esp, 4
        test eax, eax
        jz keep_word
        popad
        popfd
        jmp dword ptr [wordBoundaryNext]
    keep_word:
        popad
    native_boundary:
        popfd
        jmp dword ptr [wordBoundaryOriginal]
    }
}

static BOOL WINAPI initializeSystem(PINIT_ONCE, void*, void**) {
    wchar_t path[MAX_PATH]{};
    UINT length = GetSystemDirectoryW(path, MAX_PATH);
    if (!length || length + 12 >= MAX_PATH) return FALSE;
    wcscat_s(path, L"\\winmm.dll");
    HMODULE system = LoadLibraryW(path);
    if (!system) return FALSE;
    for (unsigned i = 0; i < AVZH_FORWARD_COUNT; ++i) {
        LPCSTR name = avzh_forward_names[i];
        g_forwards[i] = GetProcAddress(system, name ? name : MAKEINTRESOURCEA(avzh_forward_ordinals[i]));
    }
    return TRUE;
}

extern "C" void __cdecl ResolveForward(unsigned index) {
    if (!InitOnceExecuteOnce(&systemSetup, initializeSystem, nullptr, nullptr) ||
        index >= AVZH_FORWARD_COUNT || !g_forwards[index]) ExitProcess(ERROR_PROC_NOT_FOUND);
}

static BOOL WINAPI initialize(PINIT_ONCE, void*, void**) {
    auto base = reinterpret_cast<unsigned char*>(GetModuleHandleW(nullptr));
    imageBase = reinterpret_cast<uintptr_t>(base);
    wordBoundaryNext = base + 0xa22f;
    const auto dos = reinterpret_cast<IMAGE_DOS_HEADER*>(base);
    const auto nt = reinterpret_cast<IMAGE_NT_HEADERS*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE || nt->OptionalHeader.SizeOfImage < 0x181ed7 ||
        memcmp(base + 0x181ec8, "Start New Game", sizeof("Start New Game"))) return TRUE;
    struct Hook { uint32_t rva; unsigned char prefix[7]; void* detour; void** original; };
    const Hook hooks[] = {
        {0xa0c0, {0xb8,0xac,0x10,0,0,0xe8,0xa6}, paragraphHook, &paragraphOriginal},
        {0xb2f0, {0x51,0x53,0x55,0x8b,0x6c,0x24,0x20}, labelHook, &labelOriginal},
        {0xb3d0, {0xb8,0x24,0x27,0,0,0xe8,0x96}, tooltipHook, &tooltipOriginal},
        {0xb770, {0x55,0x8b,0xec,0x83,0xe4,0xf8,0x83}, messageHook, &messageOriginal},
        {0xba50, {0x8a,0x44,0x24,0x18,0x83,0xec,0x10}, glyphHook, &glyphOriginal},
        {0x1c60, {0x8b,0x4c,0x24,0x14,0x8b,0x54,0x24}, spriteHook, &spriteOriginal},
        {0x4ff0, {0x51,0x83,0x3d,0x60,0x4b,0x86,0x09}, paragraphSpriteHook, &paragraphSpriteOriginal},
        {0xa21b, {0x3c,0x20,0x74,0x10,0x3c,0x0d,0x74}, wordBoundaryHook, &wordBoundaryOriginal},
        {0x1487b9, {0x8b,0xff,0x55,0x8b,0xec,0x56,0x33}, aliasCompareHook, &compareOriginal},
    };
    for (const auto& hook : hooks) {
        if (memcmp(base + hook.rva, hook.prefix, sizeof(hook.prefix))) {
            logLine("Game code differs from Steam build 4198045.\r\n");
            return TRUE;
        }
    }
    wchar_t path[MAX_PATH]{};
    if (!localPath(path, L"\\KOTCChinese\\display_lookup.bin")) return TRUE;
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) return TRUE;
    const bool loaded = loadLookup(file);
    CloseHandle(file);
    if (!loaded) {
        logLine("Translation lookup could not be read.\r\n");
        return TRUE;
    }
    if (MH_Initialize() != MH_OK) return TRUE;
    bool armed = true;
    for (const auto& hook : hooks) {
        if (MH_CreateHook(base + hook.rva, hook.detour, hook.original) != MH_OK ||
            MH_QueueEnableHook(base + hook.rva) != MH_OK) {
            armed = false;
            break;
        }
    }
    if (armed) armed = MH_ApplyQueued() == MH_OK;
    if (!armed) MH_Uninitialize();
    logLine(armed ? "Translation renderer active.\r\n" : "Translation hook setup failed.\r\n");
    return TRUE;
}

extern "C" DWORD WINAPI ProxyClock() {
    ResolveForward(AVZH_CLOCK_INDEX);
    return reinterpret_cast<DWORD(WINAPI*)()>(g_forwards[AVZH_CLOCK_INDEX])();
}

static DWORD WINAPI bootstrap(void*) {
    InitOnceExecuteOnce(&setup, initialize, nullptr, nullptr);
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE, DWORD reason, void*) {
    if (reason == DLL_PROCESS_ATTACH) {
        HANDLE thread = CreateThread(nullptr, 0, bootstrap, nullptr, 0, nullptr);
        if (thread) CloseHandle(thread);
    }
    return TRUE;
}

#include "forward_stubs.inc"
