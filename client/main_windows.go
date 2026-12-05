//go:build windows

package main

import (
	"fmt"
	"log"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/windows"
)

const sampleInterval = 5 * time.Second

func main() {
	local, err := windows.KnownFolderPath(windows.FOLDERID_LocalAppData, 0)
	if err != nil {
		os.Exit(1)
	}
	dataDir := filepath.Join(local, "Medienzeit")
	os.MkdirAll(dataDir, 0o700)
	log.SetOutput(&rotatingLog{path: filepath.Join(dataDir, "client.log"), max: 1 << 20})
	log.SetFlags(log.LstdFlags)

	// one instance per user session (the scheduled task retries every 5 minutes)
	name, _ := windows.UTF16PtrFromString(`Local\MedienzeitClient`)
	if _, err := windows.CreateMutex(nil, false, name); err == windows.ERROR_ALREADY_EXISTS {
		return
	}

	programData, _ := windows.KnownFolderPath(windows.FOLDERID_ProgramData, 0)
	cfg, err := LoadConfig(filepath.Join(programData, "Medienzeit", "config.json"))
	if err != nil {
		log.Printf("Konfiguration fehlt oder ist ungültig: %v", err)
		os.Exit(1)
	}

	bufPath := filepath.Join(dataDir, "buffer.json")
	tr := &Tracker{Done: LoadBuffer(bufPath)}
	sender := NewSender(cfg, nil)
	log.Printf("gestartet, %d gepufferte Segmente", len(tr.Done))

	ticker := time.NewTicker(sampleInterval)
	defer ticker.Stop()
	failing := false
	for {
		select {
		case now := <-ticker.C:
			observe(tr, now)
			sender.MaybeStart(now, tr)
		case r := <-sender.Results:
			if err := sender.Handle(r, tr, time.Now()); err != nil {
				if !failing {
					log.Printf("Senden fehlgeschlagen (wird wiederholt): %v", err)
				}
				failing = true
			} else if failing {
				log.Printf("Senden wieder erfolgreich")
				failing = false
			}
			if err := SaveBuffer(bufPath, tr.Snapshot()); err != nil {
				log.Printf("Puffer speichern fehlgeschlagen: %v", err)
			}
		}
	}
}

// observe never lets a failing Win32 call crash the client.
func observe(tr *Tracker, now time.Time) {
	defer func() {
		if r := recover(); r != nil {
			log.Printf("Fehler bei der Erfassung: %v", r)
		}
	}()
	active, exe, lbl := sample(now.Unix())
	tr.Observe(now.Unix(), active, exe, lbl)
}

// rotatingLog keeps client.log below max bytes (one old file client.log.1).
type rotatingLog struct {
	path string
	max  int64
}

func (l *rotatingLog) Write(p []byte) (int, error) {
	if st, err := os.Stat(l.path); err == nil && st.Size() > l.max {
		os.Rename(l.path, l.path+".1")
	}
	f, err := os.OpenFile(l.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	return fmt.Fprint(f, string(p))
}
