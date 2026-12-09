// E2 probe for the fixed, ASCII-only demonstration domain.
package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
)

func decide(inputs map[string]any) map[string]string {
	canonical, err := json.Marshal(inputs)
	if err != nil {
		panic(err)
	}
	verdict := "allow"
	switch {
	case inputs["version"] != json.Number("1"):
		verdict = "unsupported_version"
	case inputs["profile"] != "strict" && inputs["profile"] != "scaffold":
		verdict = "invalid_profile"
	case inputs["contract"] != "approved" && (inputs["profile"] != "scaffold" || inputs["contract"] != "draft"):
		verdict = "hold_contract"
	}
	return map[string]string{"verdict": verdict, "digest": fmt.Sprintf("%x", sha256.Sum256(canonical))}
}

func main() {
	decoder := json.NewDecoder(os.Stdin)
	decoder.UseNumber()
	var inputs map[string]any
	if len(os.Args) == 2 && os.Args[1] == "compose" {
		var steps []map[string]any
		if err := decoder.Decode(&steps); err != nil {
			panic(err)
		}
		inputs = steps[0]
	} else if err := decoder.Decode(&inputs); err != nil {
		panic(err)
	}
	if err := json.NewEncoder(os.Stdout).Encode(decide(inputs)); err != nil {
		panic(err)
	}
}
