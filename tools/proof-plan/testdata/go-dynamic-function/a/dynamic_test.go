package cirdynamic

import "testing"

func TestRun(t *testing.T) {
	if Run() != 1 {
		t.Fatal("unexpected result")
	}
}
