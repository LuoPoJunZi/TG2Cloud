// The original standalone probe is independent of cmd/media.
package main

import (
	"fmt"
	"os"

	"github.com/LuoPoJunZi/TG2Cloud/media/internal/p115"
)

func main() {
	if err := p115.RunProbe(); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
