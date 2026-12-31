package p115

import "testing"

func TestResponseLimit(t *testing.T) {
	s := &stub{t: t, fault: "oversize"}
	d := drive{"test-token", "42", client(s)}
	if _, err := d.lookup(t.Context(), "test.mp4"); err == nil {
		t.Fatal("oversize response treated as absence")
	}
}
