package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"
	"time"
)

type fakeServer struct {
	status   int
	received [][]Segment
	auth     []string
}

func (f *fakeServer) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	var body struct{ Segments []Segment }
	json.NewDecoder(r.Body).Decode(&body)
	f.received = append(f.received, body.Segments)
	f.auth = append(f.auth, r.Header.Get("Authorization"))
	w.WriteHeader(f.status)
}

func setup(t *testing.T, status int) (*fakeServer, *Sender, *Tracker) {
	f := &fakeServer{status: status}
	srv := httptest.NewTLSServer(f)
	t.Cleanup(srv.Close)
	s := NewSender(Config{ServerURL: srv.URL, Token: "secret"}, srv.Client())
	tr := &Tracker{}
	tr.Observe(0, true, "a.exe", "A")
	tr.Observe(5, true, "a.exe", "A")
	tr.Observe(10, false, "", "")
	tr.Observe(20, true, "b.exe", "B")
	tr.Observe(25, true, "b.exe", "B")
	return f, s, tr
}

func roundTrip(s *Sender, tr *Tracker, now time.Time) error {
	s.MaybeStart(now, tr)
	return s.Handle(<-s.Results, tr, now)
}

func TestSuccessfulSendAcksCompletedSegments(t *testing.T) {
	f, s, tr := setup(t, 200)
	now := time.Unix(100, 0)
	if err := roundTrip(s, tr, now); err != nil {
		t.Fatal(err)
	}
	if len(f.received[0]) != 2 || f.auth[0] != "Bearer secret" {
		t.Fatalf("sent %+v auth %q", f.received, f.auth)
	}
	if len(tr.Done) != 0 || tr.Cur == nil {
		t.Fatalf("completed must be acked, running kept: %+v %+v", tr.Done, tr.Cur)
	}
	if !s.next.Equal(now.Add(SendInterval)) {
		t.Fatalf("next send %v", s.next)
	}
}

func TestFailureKeepsDataAndBacksOff(t *testing.T) {
	_, s, tr := setup(t, 500)
	now := time.Unix(100, 0)
	var waits []time.Duration
	for i := 0; i < 6; i++ {
		if err := roundTrip(s, tr, now); err == nil {
			t.Fatal("expected error")
		}
		waits = append(waits, s.next.Sub(now))
		now = s.next
	}
	want := []time.Duration{time.Minute, 2 * time.Minute, 4 * time.Minute, 8 * time.Minute, 10 * time.Minute, 10 * time.Minute}
	for i := range want {
		if waits[i] != want[i] {
			t.Fatalf("backoff %v, want %v", waits, want)
		}
	}
	if len(tr.Done) != 1 {
		t.Fatal("data must be kept on failure")
	}
}

func TestEmptyHeartbeatIsSent(t *testing.T) {
	f := &fakeServer{status: 200}
	srv := httptest.NewTLSServer(f)
	defer srv.Close()
	s := NewSender(Config{ServerURL: srv.URL, Token: "x"}, srv.Client())
	if err := roundTrip(s, &Tracker{}, time.Unix(0, 0)); err != nil || len(f.received) != 1 || len(f.received[0]) != 0 {
		t.Fatalf("err=%v received=%+v", err, f.received)
	}
}

func TestNotDueOrInflightDoesNothing(t *testing.T) {
	_, s, tr := setup(t, 200)
	s.next = time.Unix(1000, 0)
	s.MaybeStart(time.Unix(999, 0), tr)
	if s.inflight {
		t.Fatal("must not send before due")
	}
	s.MaybeStart(time.Unix(1000, 0), tr)
	s.MaybeStart(time.Unix(1000, 0), tr) // second call while in flight is ignored
	s.Handle(<-s.Results, tr, time.Unix(1000, 0))
	select {
	case <-s.Results:
		t.Fatal("only one request may be in flight")
	case <-time.After(50 * time.Millisecond):
	}
}

func TestConfigRequiresHTTPS(t *testing.T) {
	dir := t.TempDir()
	p := filepath.Join(dir, "config.json")
	os.WriteFile(p, []byte(`{"server_url":"http://x","token":"t"}`), 0o600)
	if _, err := LoadConfig(p); err == nil {
		t.Fatal("http must be rejected")
	}
	os.WriteFile(p, []byte(`{"server_url":"https://x/","token":"t"}`), 0o600)
	c, err := LoadConfig(p)
	if err != nil || c.ServerURL != "https://x" {
		t.Fatalf("%v %+v", err, c)
	}
}

func TestBufferRoundTrip(t *testing.T) {
	p := filepath.Join(t.TempDir(), "buffer.json")
	segs := []Segment{{1, 2, "a.exe", "A"}}
	if err := SaveBuffer(p, segs); err != nil {
		t.Fatal(err)
	}
	if got := LoadBuffer(p); len(got) != 1 || got[0] != segs[0] {
		t.Fatalf("got %+v", got)
	}
	os.WriteFile(p, []byte("garbage"), 0o600)
	if LoadBuffer(p) != nil {
		t.Fatal("corrupt buffer must be ignored")
	}
}
