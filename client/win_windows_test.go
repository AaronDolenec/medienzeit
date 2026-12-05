//go:build windows

package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestImagePathOfOwnProcess(t *testing.T) {
	exe, _ := os.Executable()
	got := imagePath(uint32(os.Getpid()))
	if !strings.EqualFold(filepath.Base(got), filepath.Base(exe)) {
		t.Fatalf("imagePath = %q, want %q", got, exe)
	}
	if imagePath(4) != "" { // System process: no access, must not crash
		t.Logf("system process path readable: %q", imagePath(4))
	}
}

func TestFileDescriptionOfSystemPrograms(t *testing.T) {
	win := os.Getenv("SystemRoot")
	for _, name := range []string{"notepad.exe", "explorer.exe"} {
		path := filepath.Join(win, name)
		if name == "notepad.exe" {
			path = filepath.Join(win, "System32", name)
		}
		desc := fileDescription(path)
		t.Logf("%s -> %q", name, desc)
		if desc == "" {
			t.Errorf("no FileDescription for %s", path)
		}
	}
	if fileDescription(`C:\does\not\exist.exe`) != "" {
		t.Error("missing file must give empty description")
	}
}

func TestLabelFallsBackToExeAndIsCached(t *testing.T) {
	if l := label(`C:\does\not\exist.exe`, "exist.exe"); l != "exist.exe" {
		t.Fatalf("label = %q", l)
	}
	if _, ok := labelCache[`C:\does\not\exist.exe`]; !ok {
		t.Fatal("label must be cached")
	}
}

func TestInputAndPowerCallsDoNotFail(t *testing.T) {
	idle := inputIdleSeconds()
	if idle < 0 {
		t.Fatalf("idle = %d", idle)
	}
	t.Logf("idle=%ds displayRequired=%v controller=%v", idle, displayRequired(), controllerInput())
}

func TestSampleDoesNotCrash(t *testing.T) {
	active, exe, lbl := sample(1_800_000_000)
	t.Logf("sample: active=%v exe=%q label=%q", active, exe, lbl)
	if active && exe == "" {
		t.Fatal("active sample needs a program")
	}
}
