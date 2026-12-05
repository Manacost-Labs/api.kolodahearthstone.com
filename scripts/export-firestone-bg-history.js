// Run in Firestone's own renderer with the player's approval.
// Read the match history and download a local JSON file.
(async () => {
    const modes = new Set(["battlegrounds", "battlegrounds-friendly", "battlegrounds-duo"]);
    const fields = [
        "reviewId", "gameMode", "creationTimestamp", "buildNumber", "playerCardId",
        "gameDurationTurns", "gameDurationSeconds", "additionalResult", "result",
        "playerRank", "newPlayerRank", "bgsPerfectGame", "bgsAvailableTribes",
        "bgsBannedTribes", "bgsAnomalies", "bgsCompArchetype", "finalComp", "replayKey",
    ];
    const db = await new Promise((resolve, reject) => {
        const request = indexedDB.open("FirestoneDB");
        request.onupgradeneeded = () => request.transaction.abort();
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(new Error("Open the Firestone window with your game history loaded."));
    });
    const rows = [];
    try {
        await new Promise((resolve, reject) => {
            const transaction = db.transaction("matchHistory", "readonly");
            const cursorRequest = transaction.objectStore("matchHistory").openCursor();
            transaction.oncomplete = resolve;
            transaction.onabort = () => reject(transaction.error);
            cursorRequest.onsuccess = () => {
                const cursor = cursorRequest.result;
                if (!cursor) return;
                const match = cursor.value;
                if (modes.has(match.gameMode)) {
                    const row = Object.fromEntries(fields.filter((key) => key in match).map((key) => [key, match[key]]));
                    const stats = match.postMatchStats;
                    if (Array.isArray(stats?.boardHistory)) {
                        row.postMatchStats = { boardHistory: stats.boardHistory };
                    }
                    rows.push(row);
                }
                cursor.continue();
            };
        });
    } finally {
        db.close();
    }
    const href = URL.createObjectURL(new Blob([JSON.stringify(rows)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = href;
    link.download = `firestone-battlegrounds-history-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(href), 1000);
    console.info(`Exported ${rows.length} Battlegrounds matches from Firestone.`);
})();
