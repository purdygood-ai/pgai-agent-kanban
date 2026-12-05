-- | Command greeter serves a greeting over HTTP.
module Main (main) where

import qualified Data.ByteString.Char8 as B
import qualified Data.ByteString.Lazy.Char8 as L
import Data.Char (isSpace)
import Data.Time.Clock (UTCTime, diffUTCTime, getCurrentTime)
import Network.HTTP.Types (status200, status404)
import Network.Wai (Application, pathInfo, queryString, responseLBS)
import Network.Wai.Handler.Warp (run)

-- | Greeter builds greetings with a fixed salutation.
data Greeter = Greeter
  { salutation :: String
  , started :: UTCTime
  }

-- | newGreeter returns a greeter that says the salutation.
newGreeter :: String -> IO Greeter
newGreeter word = Greeter word <$> getCurrentTime

-- | greet greets name, or the world when name is empty.
greet :: Greeter -> String -> String
greet g name = salutation g ++ ", " ++ who ++ "!"
  where
    trimmed = trim name
    who = if null trimmed then "world" else trimmed

-- | trim drops leading and trailing white space.
trim :: String -> String
trim = dropWhileEnd isSpace . dropWhile isSpace
  where
    dropWhileEnd p = reverse . dropWhile p . reverse

-- | uptime reports how long the greeter has run, in whole seconds.
uptime :: Greeter -> IO Integer
uptime g = do
  now <- getCurrentTime
  return (round (diffUTCTime now (started g)))

-- | nameParam reads the name query parameter, empty when it is absent.
nameParam :: [(B.ByteString, Maybe B.ByteString)] -> String
nameParam params = maybe "" B.unpack (lookup "name" params >>= id)

-- | routes answers /greet and /health, and 404 for anything else.
routes :: Greeter -> Application
routes g request respond = case pathInfo request of
  ["greet"] -> respond (text (greet g (nameParam (queryString request))))
  ["health"] -> do
    seconds <- uptime g
    respond (text ("ok " ++ show seconds ++ "s"))
  _ -> respond (responseLBS status404 [] (L.pack "not found"))
  where
    text body = responseLBS status200 [] (L.pack (body ++ "\n"))

main :: IO ()
main = do
  g <- newGreeter "Hello"
  putStrLn "listening on 127.0.0.1:8080"
  run 8080 (routes g)
