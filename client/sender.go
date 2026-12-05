package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

const (
	SendInterval = 60 * time.Second
	MaxBackoff   = 10 * time.Minute
	BatchSize    = 500
)

type Config struct {
	ServerURL string `json:"server_url"`
	Token     string `json:"token"`
}

func LoadConfig(path string) (Config, error) {
	var c Config
	data, err := os.ReadFile(path)
	if err != nil {
		return c, err
	}
	if err := json.Unmarshal(data, &c); err != nil {
		return c, err
	}
	c.ServerURL = strings.TrimRight(c.ServerURL, "/")
	if !strings.HasPrefix(c.ServerURL, "https://") || c.Token == "" {
		return c, errors.New("config: https server_url and token required")
	}
	return c, nil
}

type sendResult struct {
	batch []Segment
	err   error
}

// Sender posts batches asynchronously; at most one request is in flight.
type Sender struct {
	cfg      Config
	client   *http.Client
	next     time.Time
	backoff  time.Duration
	inflight bool
	Results  chan sendResult
}

func NewSender(cfg Config, client *http.Client) *Sender {
	if client == nil {
		client = &http.Client{Timeout: 10 * time.Second}
	}
	return &Sender{cfg: cfg, client: client, Results: make(chan sendResult, 1)}
}

// MaybeStart sends the current batch if due (also as heartbeat when empty).
func (s *Sender) MaybeStart(now time.Time, t *Tracker) {
	if s.inflight || now.Before(s.next) {
		return
	}
	s.inflight = true
	batch := t.Batch(BatchSize)
	go func() { s.Results <- sendResult{batch, s.post(batch)} }()
}

// Handle processes a finished request; returns the error for logging.
func (s *Sender) Handle(r sendResult, t *Tracker, now time.Time) error {
	s.inflight = false
	if r.err != nil {
		if s.backoff == 0 {
			s.backoff = SendInterval
		} else if s.backoff *= 2; s.backoff > MaxBackoff {
			s.backoff = MaxBackoff
		}
		s.next = now.Add(s.backoff)
		return r.err
	}
	s.backoff = 0
	t.Ack(r.batch)
	if len(t.Done) >= BatchSize { // more waiting: send again soon
		s.next = now
	} else {
		s.next = now.Add(SendInterval)
	}
	return nil
}

func (s *Sender) post(batch []Segment) error {
	body, err := json.Marshal(map[string][]Segment{"segments": batch})
	if err != nil {
		return err
	}
	req, err := http.NewRequest(http.MethodPost, s.cfg.ServerURL+"/api/ingest", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+s.cfg.Token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := s.client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	io.Copy(io.Discard, io.LimitReader(resp.Body, 64<<10))
	if resp.StatusCode < 200 || resp.StatusCode > 299 {
		return fmt.Errorf("server answered %s", resp.Status)
	}
	return nil
}

// SaveBuffer writes the segments atomically (temp file + rename).
func SaveBuffer(path string, segs []Segment) error {
	data, err := json.Marshal(segs)
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, data, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func LoadBuffer(path string) []Segment {
	var segs []Segment
	data, err := os.ReadFile(path)
	if err != nil || json.Unmarshal(data, &segs) != nil {
		return nil
	}
	if len(segs) > MaxBuffer {
		segs = segs[len(segs)-MaxBuffer:]
	}
	return segs
}
