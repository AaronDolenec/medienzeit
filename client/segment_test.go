package main

import "testing"

func TestContinuousUseExtendsSegment(t *testing.T) {
	var tr Tracker
	for i := int64(0); i <= 60; i += 5 {
		tr.Observe(1000+i, true, "chrome.exe", "Google Chrome")
	}
	if len(tr.Done) != 0 || tr.Cur == nil || tr.Cur.Start != 1000 || tr.Cur.End != 1060 {
		t.Fatalf("unexpected state: %+v %+v", tr.Done, tr.Cur)
	}
}

func TestGapLongerThan15sStartsNewSegment(t *testing.T) {
	var tr Tracker
	tr.Observe(1000, true, "a.exe", "A")
	tr.Observe(1005, true, "a.exe", "A")
	tr.Observe(1020, true, "a.exe", "A") // 15 s: still continuous
	tr.Observe(1036, true, "a.exe", "A") // 16 s: standby -> new segment
	if len(tr.Done) != 1 || tr.Done[0] != (Segment{1000, 1020, "a.exe", "A"}) {
		t.Fatalf("done: %+v", tr.Done)
	}
	if tr.Cur.Start != 1036 {
		t.Fatalf("cur: %+v", tr.Cur)
	}
}

func TestInactiveClosesSegment(t *testing.T) {
	var tr Tracker
	tr.Observe(1000, true, "a.exe", "A")
	tr.Observe(1005, true, "a.exe", "A")
	tr.Observe(1010, false, "", "")
	if tr.Cur != nil || len(tr.Done) != 1 || tr.Done[0].End != 1005 {
		t.Fatalf("state: %+v %+v", tr.Done, tr.Cur)
	}
	tr.Observe(1015, false, "", "")
	if tr.Cur != nil || len(tr.Done) != 1 {
		t.Fatal("inactive samples must not create segments")
	}
}

func TestAppSwitchIsSeamless(t *testing.T) {
	var tr Tracker
	tr.Observe(1000, true, "a.exe", "A")
	tr.Observe(1005, true, "a.exe", "A")
	tr.Observe(1010, true, "b.exe", "B")
	if tr.Done[0] != (Segment{1000, 1005, "a.exe", "A"}) || *tr.Cur != (Segment{1005, 1010, "b.exe", "B"}) {
		t.Fatalf("state: %+v %+v", tr.Done, tr.Cur)
	}
}

func TestSingleSampleHasNoDurationAndNoStartCollision(t *testing.T) {
	var tr Tracker
	tr.Observe(1000, true, "a.exe", "A") // seen once
	tr.Observe(1005, true, "b.exe", "B")
	tr.Observe(1010, true, "b.exe", "B")
	if len(tr.Done) != 0 {
		t.Fatalf("zero-length segment must be dropped: %+v", tr.Done)
	}
	if tr.Cur.Start != 1005 {
		t.Fatalf("new segment must not reuse the start of the dropped one: %+v", tr.Cur)
	}
}

func TestClockGoingBackwardsStartsNewSegment(t *testing.T) {
	var tr Tracker
	tr.Observe(1000, true, "a.exe", "A")
	tr.Observe(1005, true, "a.exe", "A")
	tr.Observe(900, true, "a.exe", "A")
	if len(tr.Done) != 1 || tr.Cur.Start != 900 {
		t.Fatalf("state: %+v %+v", tr.Done, tr.Cur)
	}
}

func TestSegmentsAreSplitAtServerLimit(t *testing.T) {
	var tr Tracker
	for now := int64(0); now <= MaxSegmentLen+10; now += 5 {
		tr.Observe(now, true, "a.exe", "A")
	}
	if len(tr.Done) != 1 || tr.Done[0].End-tr.Done[0].Start > MaxSegmentLen {
		t.Fatalf("done: %+v", tr.Done)
	}
	if tr.Cur.Start != tr.Done[0].End {
		t.Fatalf("split must be seamless: %+v %+v", tr.Done, tr.Cur)
	}
}

func TestBufferIsCapped(t *testing.T) {
	var tr Tracker
	for i := int64(0); i < MaxBuffer+10; i++ {
		base := i * 100
		tr.Observe(base, true, "a.exe", "A")
		tr.Observe(base+5, true, "a.exe", "A")
		tr.Observe(base+10, false, "", "")
	}
	if len(tr.Done) != MaxBuffer || tr.Done[0].Start != 1000 {
		t.Fatalf("len=%d first=%+v", len(tr.Done), tr.Done[0])
	}
}

func TestBatchAndAck(t *testing.T) {
	var tr Tracker
	for i := int64(0); i < 3; i++ {
		tr.Observe(i*100, true, "a.exe", "A")
		tr.Observe(i*100+5, true, "a.exe", "A")
		tr.Observe(i*100+10, false, "", "")
	}
	tr.Observe(1000, true, "b.exe", "B")
	tr.Observe(1005, true, "b.exe", "B")

	batch := tr.Batch(3) // 2 completed + running
	if len(batch) != 3 || batch[2].Exe != "b.exe" {
		t.Fatalf("batch: %+v", batch)
	}
	// while the request is in flight, b grows and is then completed by a switch to c
	tr.Observe(1010, true, "b.exe", "B")
	tr.Observe(1015, true, "c.exe", "C")
	tr.Ack(batch)
	// the unsent completed segment stays; b stays too because it changed after sending
	if len(tr.Done) != 2 || tr.Done[0].Start != 200 || tr.Done[1] != (Segment{1000, 1010, "b.exe", "B"}) {
		t.Fatalf("after ack: %+v", tr.Done)
	}
	if tr.Cur == nil || tr.Cur.Exe != "c.exe" {
		t.Fatal("running segment must stay")
	}
}

func TestSnapshotIncludesRunningSegment(t *testing.T) {
	var tr Tracker
	tr.Observe(0, true, "a.exe", "A")
	tr.Observe(5, true, "a.exe", "A")
	if s := tr.Snapshot(); len(s) != 1 || s[0].End != 5 {
		t.Fatalf("snapshot: %+v", s)
	}
}
