package buildinfo

import (
	"runtime/debug"
)

// These variables are populated at link time via -ldflags so release
// correlation never depends on laravel.Version (which reports 0.1.0 in v0.2.0).
var (
	BuildID   = "dev"
	GitCommit = "unknown"
	BuiltAt   = "unknown"
)

// Info describes the compiled hs-api binary and its Go/Laravel Go versions.
type Info struct {
	BuildID        string `json:"build_id"`
	GitCommit      string `json:"git_commit"`
	BuiltAt        string `json:"built_at"`
	GoVersion      string `json:"go_version"`
	LaravelVersion string `json:"laravel_module_version"`
}

// Current returns structured metadata for readiness and CLI version output.
func Current() Info {
	info := Info{
		BuildID:        BuildID,
		GitCommit:      GitCommit,
		BuiltAt:        BuiltAt,
		GoVersion:      "unknown",
		LaravelVersion: "unknown",
	}
	if bi, ok := debug.ReadBuildInfo(); ok {
		info.GoVersion = bi.GoVersion
		for _, dep := range bi.Deps {
			if dep.Path == "go.laravel.com" {
				info.LaravelVersion = dep.Version
				break
			}
		}
	}
	return info
}
