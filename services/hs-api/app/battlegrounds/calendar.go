package battlegrounds

import (
	"fmt"
	"strconv"
	"strings"
	"sync"
	"time"
)

var (
	warsawOnce sync.Once
	warsawLoc  *time.Location
	warsawErr  error
)

func loadWarsawLocation() (*time.Location, error) {
	warsawOnce.Do(func() {
		warsawLoc, warsawErr = time.LoadLocation(Timezone)
	})
	return warsawLoc, warsawErr
}

// PlayedDayWarsaw converts an epoch millisecond timestamp to YYYY-MM-DD in Europe/Warsaw,
// matching app/firestone_bg_match_facts.py (_played_at).
func PlayedDayWarsaw(playedAtMs int64) (string, error) {
	loc, err := loadWarsawLocation()
	if err != nil {
		return "", fmt.Errorf("load %s timezone: %w", Timezone, err)
	}
	return time.UnixMilli(playedAtMs).In(loc).Format("2006-01-02"), nil
}

// PartitionMonth returns YYYYMM for a valid YYYY-MM-DD played_day, or 0 when played_day is nil/empty.
// Missing played_day uses 0 in ClickHouse physical keys while staying NULL in the API column.
func PartitionMonth(playedDay *string) (uint32, error) {
	if playedDay == nil || *playedDay == "" {
		return 0, nil
	}
	parts := strings.Split(*playedDay, "-")
	if len(parts) != 3 {
		return 0, fmt.Errorf("invalid played_day %q", *playedDay)
	}
	ym, err := strconv.ParseUint(parts[0]+parts[1], 10, 32)
	if err != nil {
		return 0, fmt.Errorf("parse partition month from %q: %w", *playedDay, err)
	}
	return uint32(ym), nil
}
