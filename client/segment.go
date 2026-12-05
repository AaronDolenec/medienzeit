package main

// Platform independent segment tracking (tested on any OS).

const (
	MaxGap        = 15    // seconds; a longer gap (standby, lock) starts a new segment
	MaxBuffer     = 5000  // completed segments kept while offline
	MaxSegmentLen = 86400 // server limit per segment
)

type Segment struct {
	Start int64  `json:"start"`
	End   int64  `json:"end"`
	Exe   string `json:"exe"`
	Label string `json:"label"`
}

// Tracker turns 5-second samples into segments of continuous use of one program.
type Tracker struct {
	Done []Segment // completed, not yet acknowledged by the server
	Cur  *Segment  // running segment
}

// Observe records one sample taken at unix time now.
func (t *Tracker) Observe(now int64, active bool, exe, label string) {
	if c := t.Cur; c != nil {
		continuous := active && now >= c.End && now-c.End <= MaxGap
		if continuous && c.Exe == exe && now-c.Start < MaxSegmentLen {
			c.End = now
			return
		}
		t.closeCurrent()
		if continuous && c.End > c.Start {
			// seamless switch to another program: no time is lost between samples
			t.Cur = &Segment{Start: c.End, End: now, Exe: exe, Label: label}
			return
		}
	}
	if active {
		t.Cur = &Segment{Start: now, End: now, Exe: exe, Label: label}
	}
}

func (t *Tracker) closeCurrent() {
	if c := t.Cur; c != nil && c.End > c.Start { // a single sample has no duration
		t.Done = append(t.Done, *c)
		if over := len(t.Done) - MaxBuffer; over > 0 {
			t.Done = append([]Segment(nil), t.Done[over:]...)
		}
	}
	t.Cur = nil
}

// Batch returns up to max completed segments plus the running one.
func (t *Tracker) Batch(max int) []Segment {
	n := len(t.Done)
	if n > max-1 {
		n = max - 1
	}
	out := append(make([]Segment, 0, n+1), t.Done[:n]...)
	if c := t.Cur; c != nil && c.End > c.Start {
		out = append(out, *c)
	}
	return out
}

// Ack removes acknowledged completed segments (the running one stays).
func (t *Tracker) Ack(sent []Segment) {
	seen := make(map[Segment]bool, len(sent))
	for _, s := range sent {
		seen[s] = true
	}
	kept := t.Done[:0]
	for _, s := range t.Done {
		if !seen[s] {
			kept = append(kept, s)
		}
	}
	t.Done = kept
}

// Snapshot is what gets persisted: completed segments plus the running one.
func (t *Tracker) Snapshot() []Segment {
	out := append([]Segment(nil), t.Done...)
	if c := t.Cur; c != nil && c.End > c.Start {
		out = append(out, *c)
	}
	return out
}
