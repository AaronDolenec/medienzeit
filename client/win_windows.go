//go:build windows

package main

import (
	"fmt"
	"path/filepath"
	"strings"
	"unicode"
	"unsafe"

	"golang.org/x/sys/windows"
)

// Only the foreground program and input idle time are read.
// Window titles are never read (no GetWindowText).

const (
	idleLimit            = 300  // seconds without input -> inactive
	videoIdleLimit       = 7200 // while a program keeps the display on (video)
	esDisplayRequired    = 0x2
	systemExecutionState = 16
)

var (
	user32   = windows.NewLazySystemDLL("user32.dll")
	kernel32 = windows.NewLazySystemDLL("kernel32.dll")
	powrprof = windows.NewLazySystemDLL("powrprof.dll")
	xinput   = windows.NewLazySystemDLL("xinput1_4.dll")

	procGetLastInputInfo       = user32.NewProc("GetLastInputInfo")
	procGetTickCount           = kernel32.NewProc("GetTickCount")
	procCallNtPowerInformation = powrprof.NewProc("CallNtPowerInformation")
	procXInputGetState         = xinput.NewProc("XInputGetState")
)

// --- input -------------------------------------------------------------------

func inputIdleSeconds() int64 {
	var lii struct{ cbSize, dwTime uint32 }
	lii.cbSize = uint32(unsafe.Sizeof(lii))
	if r, _, _ := procGetLastInputInfo.Call(uintptr(unsafe.Pointer(&lii))); r == 0 {
		return 0 // unknown: rather count as active than lose time
	}
	tick, _, _ := procGetTickCount.Call()
	return int64(uint32(tick)-lii.dwTime) / 1000 // uint32 arithmetic handles wrap-around
}

func displayRequired() bool {
	var state uint32
	r, _, _ := procCallNtPowerInformation.Call(systemExecutionState, 0, 0,
		uintptr(unsafe.Pointer(&state)), unsafe.Sizeof(state))
	return r == 0 && state&esDisplayRequired != 0
}

type xinputState struct {
	Packet         uint32
	Buttons        uint16
	LT, RT         uint8
	LX, LY, RX, RY int16
}

var padPrev [4]xinputState

// controllerInput reports whether an XInput controller was used since the last sample.
func controllerInput() bool {
	if procXInputGetState.Find() != nil {
		return false // xinput1_4.dll not available
	}
	used := false
	for i := range padPrev {
		var s xinputState
		if r, _, _ := procXInputGetState.Call(uintptr(i), uintptr(unsafe.Pointer(&s))); r != 0 {
			padPrev[i] = xinputState{}
			continue
		}
		p := padPrev[i]
		if s.Buttons != 0 || s.Buttons != p.Buttons ||
			moved(int(s.LT), int(p.LT), 30) || moved(int(s.RT), int(p.RT), 30) ||
			stick(s.LX, p.LX, 7849) || stick(s.LY, p.LY, 7849) ||
			stick(s.RX, p.RX, 8689) || stick(s.RY, p.RY, 8689) {
			used = true
		}
		padPrev[i] = s
	}
	return used
}

func moved(a, b, limit int) bool { d := a - b; return d > limit || d < -limit }

// stick: deflected beyond the dead zone, or moved by more than it since the last sample.
func stick(cur, prev int16, deadzone int) bool {
	c := int(cur)
	return c > deadzone || c < -deadzone || moved(c, int(prev), deadzone)
}

// --- foreground program ------------------------------------------------------

var (
	enumParentPID, enumFoundPID uint32
	enumCallback                = windows.NewCallback(func(h windows.HWND, _ uintptr) uintptr {
		var pid uint32
		windows.GetWindowThreadProcessId(h, &pid)
		if pid != 0 && pid != enumParentPID {
			enumFoundPID = pid
			return 0 // stop
		}
		return 1
	})
)

func imagePath(pid uint32) string {
	h, err := windows.OpenProcess(windows.PROCESS_QUERY_LIMITED_INFORMATION, false, pid)
	if err != nil {
		return ""
	}
	defer windows.CloseHandle(h)
	buf := make([]uint16, 1024)
	n := uint32(len(buf))
	if windows.QueryFullProcessImageName(h, 0, &buf[0], &n) != nil {
		return ""
	}
	return windows.UTF16ToString(buf[:n])
}

// foregroundPath returns the image path of the foreground program ("" if unknown)
// and false if there is no foreground window (locked, other session, secure desktop).
func foregroundPath() (string, bool) {
	hwnd := windows.GetForegroundWindow()
	if hwnd == 0 {
		return "", false
	}
	var pid uint32
	if _, err := windows.GetWindowThreadProcessId(hwnd, &pid); err != nil || pid == 0 {
		return "", false
	}
	path := imagePath(pid)
	if strings.EqualFold(filepath.Base(path), "applicationframehost.exe") {
		// Store apps are hosted in a frame window; the real app owns a child window.
		enumParentPID, enumFoundPID = pid, 0
		windows.EnumChildWindows(hwnd, enumCallback, nil)
		if enumFoundPID != 0 {
			if p := imagePath(enumFoundPID); p != "" {
				path = p
			}
		}
	}
	return path, true
}

var labelCache = map[string]string{}

func fileDescription(path string) string {
	size, err := windows.GetFileVersionInfoSize(path, nil)
	if err != nil || size == 0 {
		return ""
	}
	buf := make([]byte, size)
	if windows.GetFileVersionInfo(path, 0, size, unsafe.Pointer(&buf[0])) != nil {
		return ""
	}
	lang := "040904b0"
	var trans *[2]uint16
	var n uint32
	if windows.VerQueryValue(unsafe.Pointer(&buf[0]), `\VarFileInfo\Translation`, unsafe.Pointer(&trans), &n) == nil && n >= 4 {
		lang = fmt.Sprintf("%04x%04x", trans[0], trans[1])
	}
	var desc *uint16
	if windows.VerQueryValue(unsafe.Pointer(&buf[0]), `\StringFileInfo\`+lang+`\FileDescription`, unsafe.Pointer(&desc), &n) != nil || n == 0 {
		return ""
	}
	return windows.UTF16PtrToString(desc)
}

func clean(s string, fallback string) string {
	s = strings.TrimSpace(strings.Map(func(r rune) rune {
		if unicode.IsControl(r) {
			return -1
		}
		return r
	}, s))
	if r := []rune(s); len(r) > 128 {
		s = string(r[:128])
	}
	if s == "" {
		return fallback
	}
	return s
}

func label(path, exe string) string {
	if l, ok := labelCache[path]; ok {
		return l
	}
	l := clean(fileDescription(path), exe)
	if len(labelCache) > 500 {
		labelCache = map[string]string{}
	}
	labelCache[path] = l
	return l
}

// --- sample ------------------------------------------------------------------

var lastControllerUse int64 = -1 << 40

// sample returns whether the user is actively using the computer and the foreground program.
func sample(now int64) (active bool, exe, lbl string) {
	path, ok := foregroundPath()
	if !ok {
		return false, "", ""
	}
	exe = clean(strings.ToLower(filepath.Base(path)), "unbekannt")
	if path == "" {
		exe = "unbekannt"
	}
	if exe == "lockapp.exe" || exe == "logonui.exe" {
		return false, "", ""
	}
	idle := inputIdleSeconds()
	if controllerInput() {
		lastControllerUse = now
	}
	if d := now - lastControllerUse; d < idle {
		idle = d
	}
	active = idle < idleLimit || (idle < videoIdleLimit && displayRequired())
	if path == "" {
		return active, exe, "unbekannt"
	}
	return active, exe, label(path, exe)
}
