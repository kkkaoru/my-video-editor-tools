import Foundation
import Testing

@testable import TranscriptCore

/// Which pasted URLs the BGM window treats as a whole channel rather than one video.
struct BGMChannelURLTests {
    @Test func channelListingsAreChannels() {
        for url in [
            "https://www.youtube.com/@Sanusagi",
            "https://www.youtube.com/@Sanusagi/videos",
            "https://www.youtube.com/@Sanusagi/shorts",
            "https://youtube.com/channel/UCOeJD05XpIh5HmVrjX_VA0w",
            "https://www.youtube.com/c/name/videos",
            "https://www.youtube.com/user/name",
        ] {
            #expect(BGMLibrary.isChannelURL(url), "\(url)")
        }
    }

    @Test func videosAndForeignHostsAreNot() {
        for url in [
            "https://www.youtube.com/watch?v=CYzeUrG3p9o",
            "https://youtu.be/CYzeUrG3p9o",
            "https://dl.tracks.co.jp/?m=10059b",
            "https://www.youtube.com.evil.example/@Sanusagi/videos",
            "not a url",
        ] {
            #expect(!BGMLibrary.isChannelURL(url), "\(url)")
        }
    }
}
