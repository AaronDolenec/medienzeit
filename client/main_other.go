//go:build !windows

package main

import "fmt"

// The client only runs on Windows; this file lets the platform independent
// parts (segment.go, sender.go) be built and tested anywhere.
func main() { fmt.Println("Medienzeit-Client läuft nur unter Windows.") }
